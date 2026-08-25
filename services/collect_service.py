# -*- coding: utf-8 -*-
"""归集流程：扫码/手动编码 → 查 BOM → 追加供应商 Excel → 搜索资料库并复制文件。

性能优化（v2）：
- 批量归集时**资料库只遍历一次**（建立 编码→文件 映射），不再每个编码全量扫描
- 批量归集时**供应商 Excel 只打开/保存一次**（所有行的追加合并成一次）
- 全局并发锁：防止批量任务与手动归集同时写同一个 Excel / 复制文件互相卡死
"""
from __future__ import annotations

import os
import shutil
import threading
from typing import Callable, Dict, List, Optional

from . import file_library
from .bom_service import BomService, BomRow, normalize_code
from .output_workbook import OutputWorkbookManager

LogFn = Optional[Callable[[str], None]]

# 归集并发锁：Excel 写入与文件复制必须串行
_collect_lock = threading.Lock()


def _log_out(log: LogFn, msg: str) -> None:
    if log:
        log(msg)


def tail_code(code: str) -> str:
    """去尾：去掉末位"修订字母"（图纸上该字母易人工出错、与 BOM 数据库不一致，
    v1.4.6 去尾匹配模式用）。仅当末位是字母且其前一位是数字时才去掉，其余原样返回。"""
    c = (code or "").strip()
    if len(c) >= 2 and c[-1].isalpha() and c[-2].isdigit():
        return c[:-1]
    return c


def tail_strip_enabled() -> bool:
    """去尾匹配开关（data/config.json 的 collect_tail_strip）。"""
    from . import config_store
    return bool(config_store.load_config().get("collect_tail_strip"))


def _collect_codes(bom: BomService, codes: List[str], supplier: Optional[dict],
                   library_folder: str, log: LogFn = None,
                   candidate_map: Optional[Dict[str, List[str]]] = None,
                   strip_tail: bool = False) -> dict:
    """核心：一次处理多个编码。返回结构化结果。

    candidate_map: {归一化编码: [候选原始串]}——拍照/上传识别传入 OCR 候选。
    当编码本身在 BOM 和资料库均无匹配、而某个候选有匹配时，自动纠正为该候选
    （反 I/1、O/0 混淆的兜底，BOM 里没有该编码时靠资料库文件名救回）。
    候选不会引入额外遍历：资料库索引构建时把候选一并查证。
    strip_tail: 去尾匹配模式（v1.4.6）。按配置开关启用后：检索 BOM/资料库时忽略
    编码末位"修订字母"（图纸人工易错），命中后以 BOM 里的编码为准写 Excel/反馈/复制。
    """
    # 1) 归一化去重
    ordered: List[str] = []
    seen = set()
    for raw in codes:
        c = normalize_code(raw)
        if c and c not in seen:
            seen.add(c)
            ordered.append(c)

    # 2) 候选扩展：把每个编码的候选纳入查询集（BOM/资料库两路查证）
    cand_pool: Dict[str, List[str]] = {}
    query_codes = list(ordered)
    if candidate_map:
        for c in ordered:
            keep = []
            for x in candidate_map.get(c, []) or []:
                n = normalize_code(x)
                if n == c or not n:
                    continue
                keep.append(x)
                if n not in query_codes:
                    query_codes.append(n)
            cand_pool[c] = keep

    # 2.5) 去尾模式：把每个查询码的去尾形式并入查询集（BOM/资料库两路查证）
    if strip_tail:
        for q in list(query_codes):
            t = tail_code(q)
            if t and t != q and t not in query_codes:
                query_codes.append(t)

    # 3) 查 BOM（整批一次：原始码 + 候选码；去尾模式下追加"忽略末位字母"匹配）
    rows_by_code: Dict[str, List[BomRow]] = {}
    ordered_rows: List[BomRow] = []
    row_seen = set()

    def _register_rows(c: str, rows: List[BomRow], tag: str = "") -> None:
        rows_by_code[c] = rows
        for r in rows:
            k = normalize_code(r.code)
            if k not in row_seen:
                row_seen.add(k)
                ordered_rows.append(r)
        _log_out(log, f"BOM 中找到 {c}{tag}（{len(rows)} 条）")

    # 去尾索引（仅 strip_tail 时构建，一次遍历全表）
    tail_index: Dict[str, List[BomRow]] = {}
    if strip_tail:
        for r in bom.rows:
            tail_index.setdefault(tail_code(normalize_code(r.code)), []).append(r)

    for c in query_codes:
        rows = bom.find_by_code(c)
        if rows:
            _register_rows(c, rows)
        elif strip_tail and tail_index.get(tail_code(c)):
            # 去尾命中：只登记在去尾键下，由 3.5 步把 ordered 快照为 BOM 编码
            _register_rows(tail_code(c), tail_index[tail_code(c)],
                           "（去尾匹配，忽略末位字母）")
        else:
            _log_out(log, f"BOM 中未找到 {c}（仍会搜索资料库文件）")

    # 3.5) 去尾模式：图纸编码末位字母与 BOM 不一致时，采用 BOM 编码为准
    # （Excel 写入、资料库文件反馈/复制全部使用 BOM 里的编码）
    if strip_tail:
        for i, c in enumerate(ordered):
            if c in rows_by_code:
                continue
            t = tail_code(c)
            rows_t = rows_by_code.get(t)
            if not rows_t:
                continue
            bc = normalize_code(rows_t[0].code)
            rows_by_code[c] = rows_t
            if bc not in rows_by_code:
                rows_by_code[bc] = rows_t
            _log_out(log, f"编码末位与 BOM 不一致，采用 BOM 编码: {c} → {bc}")
            ordered[i] = bc
            if bc not in query_codes:
                query_codes.append(bc)  # 资料库按 BOM 编码查找文件

    # 4) 资料库：一次遍历建立 编码→文件 映射（原始码 + 候选码，零额外遍历）
    file_map: Dict[str, List[file_library.FileHit]] = {}
    if library_folder and os.path.isdir(library_folder):
        _log_out(log, f"扫描资料库: {library_folder}")
        exclude_folder = (supplier or {}).get("path") or None
        file_map = file_library.build_code_file_map(
            library_folder, query_codes, exclude_folder=exclude_folder, log=log)
    else:
        _log_out(log, "资料库文件夹未设置或不存在，跳过文件搜索")

    # 5) 候选自动纠正（BOM / 资料库证据都齐了再裁决）
    #    注意 file_map 的 key 含所有查询码（可能 0 命中），要按"实际命中"判断
    for i, c in enumerate(ordered):
        if c in rows_by_code or file_map.get(c):
            continue  # 原码已有匹配，不纠正
        for cand in cand_pool.get(c, []):
            n = normalize_code(cand)
            if n in rows_by_code or file_map.get(n):
                _log_out(log, f"编码已按候选自动纠正: {c} → {n}"
                              f"（BOM/资料库匹配，反 I/1、O/0 混淆兜底）")
                ordered[i] = n
                break

    # 6) 匹配日志（按最终编码）
    for c in ordered:
        hits = file_map.get(c, [])
        if hits:
            _log_out(log, f"  {c}: 匹配 {len(hits)} 个文件 — {', '.join(h.name for h in hits[:6])}"
                          f"{' …' if len(hits) > 6 else ''}")
        else:
            _log_out(log, f"  {c}: 资料库未找到匹配文件")

    # 7) 供应商文件夹
    target = ""
    if supplier and supplier.get("path"):
        target = supplier["path"].strip()
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as e:
            _log_out(log, f"无法创建供应商文件夹 {target}: {e}")
            target = ""
    elif supplier:
        _log_out(log, "供应商未设置路径，跳过复制与 Excel 写入")

    # 8) 供应商 Excel（整批一次打开/保存；BOM 未匹配的编码也写入"仅编码"行）
    excel_path = None
    excel_added = excel_skipped = excel_code_only = 0
    if target and bom.template:
        # 有 BOM 行的 → BomRow；BOM 未匹配的 → 仅编码字符串
        append_items: List = list(ordered_rows)
        append_items += [c for c in ordered if c not in rows_by_code]
        if append_items:
            excel_path = os.path.join(target, f"{supplier['name']}.xlsx")
            try:
                with _collect_lock:
                    mgr = OutputWorkbookManager(bom.template)
                    excel_added, excel_skipped, excel_code_only = mgr.append_rows(
                        excel_path, append_items, log=log)
                _log_out(log, f"供应商 Excel 已更新: {excel_path}"
                              f"（新增 {excel_added} 行"
                              f"{f'，其中仅编码 {excel_code_only} 行（BOM 未匹配）' if excel_code_only else ''}"
                              f"，跳过重复 {excel_skipped} 行）")
            except Exception as e:
                _log_out(log, f"写入供应商 Excel 失败: {e}")
    elif target and not bom.template:
        _log_out(log, "未加载 BOM 模板（请先在 BOM 页扫描），跳过 Excel 写入，仅复制文件")

    # 9) 复制文件（按映射，一次完成）
    copied: List[str] = []
    skipped_files: List[str] = []
    copy_errors: List[str] = []
    if target and file_map:
        with _collect_lock:
            for c in ordered:
                for hit in file_map.get(c, []):
                    dest = os.path.join(target, hit.name)
                    try:
                        if os.path.exists(dest):
                            skipped_files.append(dest)
                        else:
                            shutil.copy2(hit.path, dest)
                            copied.append(dest)
                    except OSError as e:
                        # 不再静默吞错：记录失败原因（源文件被占用/只读/路径超长等）
                        copy_errors.append(f"{hit.name}（{e}）")
        _log_out(log, f"已复制 {len(copied)} 个文件到 {target}"
                      f"{f'（跳过已存在 {len(skipped_files)} 个）' if skipped_files else ''}")
        if copy_errors:
            _log_out(log, f"⚠ 复制失败 {len(copy_errors)} 个文件：")
            for err in copy_errors:
                _log_out(log, f"    {err}")
    elif not target:
        _log_out(log, "未选择供应商文件夹，文件未复制")

    return {
        "codes": ordered,
        "rows_by_code": rows_by_code,
        "excel_added": excel_added,
        "excel_skipped": excel_skipped,
        "excel_code_only": excel_code_only,
        "excel_path": excel_path,
        "copied": copied,
        "skipped_files": skipped_files,
        "copy_errors": copy_errors,
        "matched_files": {c: [h.name for h in file_map.get(c, [])] for c in ordered},
    }


def collect_code(bom: BomService, code: str, supplier: Optional[dict],
                 library_folder: str, log: LogFn = None,
                 candidates: Optional[List[str]] = None) -> dict:
    """归集单个物料编码（扫码/手动输入用）。返回结果汇总 dict（与旧版同构）。

    candidates: OCR 候选列表（含原样）；原码在 BOM/资料库均无匹配时用于自动纠正。
    """
    c = normalize_code(code)
    candidate_map = {c: candidates} if candidates and c else None
    strip_tail = tail_strip_enabled()  # v1.4.6 去尾匹配模式（全局开关）
    r = _collect_codes(bom, [c] if c else [], supplier, library_folder,
                       log=log, candidate_map=candidate_map, strip_tail=strip_tail)
    final_code = r["codes"][0] if r["codes"] else c
    return {
        "code": final_code,
        "bom_matched": bool(r["rows_by_code"].get(final_code)),
        "excel_added": r["excel_added"],
        "excel_skipped": r["excel_skipped"],
        "excel_code_only": r["excel_code_only"],
        "excel_path": r["excel_path"],
        "copied": r["copied"],
        "skipped_files": r["skipped_files"],
        "copy_errors": r["copy_errors"],
        "matched_files": r["matched_files"].get(final_code, []),
    }


def collect_many(bom: BomService, codes: List[str], supplier: Optional[dict],
                 library_folder: str, log: LogFn = None) -> dict:
    """批量归集（BOM 列表用）。返回汇总 dict（与旧版同构）。"""
    r = _collect_codes(bom, codes, supplier, library_folder, log=log)
    unmatched = [c for c in r["codes"] if not r["rows_by_code"].get(c)]
    return {
        "codes": len(r["codes"]),
        "excel_added": r["excel_added"],
        "excel_skipped": r["excel_skipped"],
        "excel_code_only": r["excel_code_only"],
        "copied": r["copied"],
        "skipped_files": r["skipped_files"],
        "copy_errors": r["copy_errors"],
        "matched": len(r["codes"]) - len(unmatched),
        "unmatched": unmatched,
    }
