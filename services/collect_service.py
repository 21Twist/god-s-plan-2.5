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


def _collect_codes(bom: BomService, codes: List[str], supplier: Optional[dict],
                   library_folder: str, log: LogFn = None) -> dict:
    """核心：一次处理多个编码。返回结构化结果。"""
    # 1) 归一化去重
    ordered: List[str] = []
    seen = set()
    for raw in codes:
        c = normalize_code(raw)
        if c and c not in seen:
            seen.add(c)
            ordered.append(c)

    # 2) 查 BOM（整批一次）
    rows_by_code: Dict[str, List[BomRow]] = {}
    ordered_rows: List[BomRow] = []
    row_seen = set()
    for c in ordered:
        rows = bom.find_by_code(c)
        if rows:
            rows_by_code[c] = rows
            for r in rows:
                k = normalize_code(r.code)
                if k not in row_seen:
                    row_seen.add(k)
                    ordered_rows.append(r)
            _log_out(log, f"BOM 中找到 {c}（{len(rows)} 条）")
        else:
            _log_out(log, f"BOM 中未找到 {c}（仍会搜索资料库文件）")

    # 3) 供应商文件夹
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

    # 4) 供应商 Excel（整批一次打开/保存；BOM 未匹配的编码也写入"仅编码"行）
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

    # 5) 资料库：一次遍历建立 编码→文件 映射
    file_map: Dict[str, List[file_library.FileHit]] = {}
    if library_folder and os.path.isdir(library_folder):
        _log_out(log, f"扫描资料库: {library_folder}")
        file_map = file_library.build_code_file_map(
            library_folder, ordered, exclude_folder=target or None, log=log)
        for c in ordered:
            hits = file_map.get(c, [])
            if hits:
                _log_out(log, f"  {c}: 匹配 {len(hits)} 个文件 — {', '.join(h.name for h in hits[:6])}"
                              f"{' …' if len(hits) > 6 else ''}")
            else:
                _log_out(log, f"  {c}: 资料库未找到匹配文件")
    else:
        _log_out(log, "资料库文件夹未设置或不存在，跳过文件搜索")

    # 6) 复制文件（按映射，一次完成）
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
                 library_folder: str, log: LogFn = None) -> dict:
    """归集单个物料编码（扫码/手动输入用）。返回结果汇总 dict（与旧版同构）。"""
    c = normalize_code(code)
    r = _collect_codes(bom, [c] if c else [], supplier, library_folder, log=log)
    return {
        "code": c,
        "bom_matched": bool(r["rows_by_code"].get(c)),
        "excel_added": r["excel_added"],
        "excel_skipped": r["excel_skipped"],
        "excel_code_only": r["excel_code_only"],
        "excel_path": r["excel_path"],
        "copied": r["copied"],
        "skipped_files": r["skipped_files"],
        "copy_errors": r["copy_errors"],
        "matched_files": r["matched_files"].get(c, []),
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
