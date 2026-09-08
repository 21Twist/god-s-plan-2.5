# -*- coding: utf-8 -*-
"""供应商 Excel 输出：移植自 FileTool.Wpf.Services.OutputWorkbookManager + NpoiCopyHelper。

- 首次生成：新建 xlsx，从 BOM 模板复制表头（值+样式+合并单元格+列宽）
- 追加：重新打开目标文件，按物料编码去重后追加 BOM 行（值+样式）
- 目标文件：{供应商文件夹}/{供应商名}.xlsx
"""
from __future__ import annotations

import datetime
import os
import re
from typing import Dict, List, Optional, Tuple

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import column_index_from_string, get_column_letter

from .bom_service import BomRow, BomTemplate, MATERIAL_HEADERS, normalize_code

_LOG = None


def _log(msg: str) -> None:
    if _LOG:
        _LOG(msg)


# ---------------------------------------------------------------- 新 5 列格式（v1.5.0）
# 供应商 Excel 固定表头：项次｜图号\物料编码｜零件名称｜材料/表面处理｜总数
# 新文件一律用此格式；已存在且表头带「材料/表面处理」标记的文件继续按此格式续写并全文重排项次；
# 其余旧格式（整行复制 BOM）文件保持旧逻辑不变。
NEW_FORMAT_HEADERS = ["项次", "图号\\物料编码", "零件名称", "材料/表面处理", "总数"]
# 表头特征：旧格式（整行复制）文件不会出现这些字面列名。
# 兼容早期「材料+表面处理」写法：内容为 材料/表面处理 用 / 连接，旧式文件续写时表头统一规范为 /
_NEW_MARKERS = ("材料/表面处理", "材料+表面处理")


def _norm_header(v) -> str:
    """表头单元格归一化（去空白/换行/大写）。"""
    if v is None:
        return ""
    return re.sub(r"\s+", "", str(v)).upper()


def _merged_value(ws, r0: int, c0: int):
    """读取单元格值；若落在合并区域内则取区域左上角的值。r0/c0 为 0 基。"""
    v = ws.cell(row=r0 + 1, column=c0 + 1).value
    if v is not None and str(v).strip() != "":
        return v
    for rg in ws.merged_cells.ranges:
        if rg.min_row - 1 <= r0 <= rg.max_row - 1 and rg.min_col - 1 <= c0 <= rg.max_col - 1:
            return ws.cell(row=rg.min_row, column=rg.min_col).value
    return v


def _first_numeric_after(ws, r0: int, c0: int, span: int = 4):
    """从 (r0,c0) 向右最多 span 列找第一个数值（用于“机台数”旁边的数字）。"""
    for cc in range(c0 + 1, min(c0 + 1 + span, ws.max_column + 1)):
        v = ws.cell(row=r0 + 1, column=cc + 1).value
        if v is None:
            continue
        if isinstance(v, (int, float)):
            return float(v)
        s = str(v).strip()
        if s.replace(".", "", 1).isdigit():
            return float(s)
    return None


def _sheet_field_map(ws):
    """在 sheet 前 100 行定位物料编码表头行，返回 (header_row0, {字段: 列0基})。

    字段：code / name / mat / surf / merged_ms / total / qty；找不到的字段为 None。
    merged_ms：单列同时含 材料(材质) 与 表面处理(表面/热处理) 关键字的“已合并”列。
    """
    for hr in range(min(100, ws.max_row)):
        colmap = {}
        for c in range(ws.max_column):
            t = _norm_header(ws.cell(row=hr + 1, column=c + 1).value)
            if not t:
                continue
            colmap[c] = t
        if not any(any(_norm_header(k) in t for k in MATERIAL_HEADERS) for t in colmap.values()):
            continue
        code_col = name_col = mat_col = surf_col = merged_col = total_col = qty_col = None
        for c, t in colmap.items():
            if any(_norm_header(k) in t for k in MATERIAL_HEADERS):
                if code_col is None:
                    code_col = c
            has_mat = ("材料" in t or "材质" in t)
            has_surf = ("表面处理" in t or "表面" in t or "热处理" in t)
            if has_mat and has_surf:
                if merged_col is None:
                    merged_col = c
                continue
            if has_mat and mat_col is None:
                mat_col = c
            if has_surf and surf_col is None:
                surf_col = c
            if "名称" in t and name_col is None:
                name_col = c
            if ("总数量" in t or "总数" in t or "合计" in t) and total_col is None:
                total_col = c
            if ("数量" in t and "备品" not in t) and qty_col is None and total_col != c:
                qty_col = c
        return hr, {
            "code": code_col, "name": name_col, "mat": mat_col,
            "surf": surf_col, "merged_ms": merged_col,
            "total": total_col, "qty": qty_col,
        }
    return None, None


def _extract_new_row(ws, hr: int, fields: dict, r0: int, cache: dict):
    """从源 BOM 行取 5 列新格式所需值（机台数缓存于 cache）。"""
    code = None
    if fields.get("code") is not None:
        v = _merged_value(ws, r0, fields["code"])
        if v is not None and str(v).strip():
            code = str(v).strip()
    name = ""
    if fields.get("name") is not None:
        v = _merged_value(ws, r0, fields["name"])
        name = "" if v is None else str(v).strip()
    matsurf = ""
    mc = fields.get("merged_ms")
    if mc is not None:
        # 源 BOM 材料+表面处理已是合并单列（如「材料及表面处理」）：整格原样照抄，不拆不拼
        v = _merged_value(ws, r0, mc)
        matsurf = "" if v is None else str(v).strip()
    else:
        # 材料、表面处理分开两列：都有值 → 「材料/表面处理」；只填有的一边；都没有 → 空
        mat = ""
        cc = fields.get("mat")
        if cc is not None:
            v = _merged_value(ws, r0, cc)
            if v is not None and str(v).strip():
                mat = str(v).strip()
        surf = ""
        cc = fields.get("surf")
        if cc is not None:
            v = _merged_value(ws, r0, cc)
            if v is not None and str(v).strip():
                surf = str(v).strip()
        matsurf = "/".join(p for p in (mat, surf) if p)
    # 总数：优先取 总数量/总数/合计 列；否则取数量类列（排除备品）×机台数
    qty = None
    tc = fields.get("total")
    if tc is not None:
        v = _merged_value(ws, r0, tc)
        if v is not None and str(v).strip() != "":
            qty = v
    else:
        qc = fields.get("qty")
        if qc is not None:
            v = _merged_value(ws, r0, qc)
            if v is not None and str(v).strip() != "":
                if "mach" not in cache:
                    m = 1
                    for rr in range(hr):  # 表头上方找“机台数”
                        found = False
                        for cc in range(ws.max_column):
                            t = _norm_header(ws.cell(row=rr + 1, column=cc + 1).value)
                            if "机台数" in t or "台数" in t:
                                m2 = _first_numeric_after(ws, rr, cc)
                                if m2 and m2 > 1:
                                    m = int(m2)
                                found = True
                                break
                        if found:
                            break
                    cache["mach"] = m
                v = v * cache["mach"] if isinstance(v, (int, float)) else v
            qty = v
    return {"code": code, "name": name, "matsurf": matsurf, "qty": qty}


def _sanitize_sheet_name(name: str, fallback: str = "BOM") -> str:
    name = re.sub(r"[\[\]:*?/\\]", "_", name or "")
    name = name.strip() or fallback
    return name[:31]


# ---------------------------------------------------------------- 样式复制
def _copy_style(src, dst) -> None:
    try:
        sf = src.font
        dst.font = Font(
            name=sf.name, size=sf.size, bold=sf.bold, italic=sf.italic,
            underline=sf.underline, strike=sf.strike, color=sf.color,
        )
    except Exception:
        pass
    try:
        f = src.fill
        dst.fill = PatternFill(
            fill_type=f.fill_type,
            start_color=f.start_color,
            end_color=f.end_color,
        )
    except Exception:
        pass
    try:
        b = src.border
        dst.border = Border(
            left=Side(style=b.left.style, color=b.left.color),
            right=Side(style=b.right.style, color=b.right.color),
            top=Side(style=b.top.style, color=b.top.color),
            bottom=Side(style=b.bottom.style, color=b.bottom.color),
        )
    except Exception:
        pass
    try:
        a = src.alignment
        dst.alignment = Alignment(
            horizontal=a.horizontal, vertical=a.vertical,
            wrap_text=a.wrap_text, text_rotation=a.text_rotation,
        )
    except Exception:
        pass
    try:
        dst.number_format = src.number_format
    except Exception:
        pass


def _copy_value(src, dst) -> None:
    v = src.value
    if v is None:
        return
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time,
                      int, float, bool)):
        dst.value = v
    elif isinstance(v, str) and v.startswith("="):
        dst.value = v  # openpyxl 视为公式写入
    else:
        dst.value = v


def _copy_row(src_ws, src_row_idx: int, dst_ws, dst_row_idx: int,
              max_col: Optional[int] = None) -> None:
    src_row = src_ws[src_row_idx + 1]
    if src_row is None:
        return
    try:
        dst_ws.row_dimensions[dst_row_idx].height = src_row.height
    except Exception:
        pass
    for src_cell in src_row:
        if max_col is not None and src_cell.column > max_col:
            break
        if src_cell.value is None:
            continue
        dst_cell = dst_ws.cell(row=dst_row_idx, column=src_cell.column)
        _copy_value(src_cell, dst_cell)
        _copy_style(src_cell, dst_cell)


def _copy_style_row(src_ws, src_row_idx: int, dst_ws, dst_row_idx: int,
                    max_col: Optional[int] = None) -> None:
    """只复制整行样式（不复制值），用于"仅编码"行的骨架。"""
    src_row = src_ws[src_row_idx + 1]
    if src_row is None:
        return
    try:
        dst_ws.row_dimensions[dst_row_idx].height = src_row.height
    except Exception:
        pass
    for src_cell in src_row:
        if max_col is not None and src_cell.column > max_col:
            break
        dst_cell = dst_ws.cell(row=dst_row_idx, column=src_cell.column)
        _copy_style(src_cell, dst_cell)


# ---------------------------------------------------------------- 输出工作簿
# 项次/序号列表头关键字：仅编码行用它生成行号
_INDEX_HEADERS = ("项次", "序号")


class OutputWorkbookManager:
    def __init__(self, template: BomTemplate):
        self.template = template

    def _find_index_col(self, style_ws) -> Optional[int]:
        """从模板表头行找“项次/序号”列（0 基）；找不到返回 0（默认第一列）。"""
        try:
            header_row = style_ws[self.template.header_row + 1]
        except Exception:
            return 0
        for cell in header_row:
            if cell.value is None:
                continue
            v = str(cell.value).replace(" ", "").replace("\n", "")
            if any(k in v for k in _INDEX_HEADERS):
                return cell.column - 1
        return 0

    @staticmethod
    def _next_index(ws, index_col: int) -> int:
        """已有数据行的最大项次 + 1（容忍“1.”、“1、”等文本前缀数字）。"""
        max_idx = 0
        for r in ws.iter_rows(min_row=2, values_only=True):
            if index_col >= len(r):
                continue
            v = r[index_col]
            if v is None:
                continue
            m = re.match(r"\s*(\d+)", str(v))
            if m:
                max_idx = max(max_idx, int(m.group(1)))
        return max_idx + 1

    def _new_workbook(self, sheet_name: str):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = sheet_name
        # 列宽
        src_wb = openpyxl.load_workbook(self.template.source_path, data_only=True)
        src_ws = src_wb[self.template.sheet_name]
        for dim in src_ws.column_dimensions.values():
            try:
                col_num = column_index_from_string(dim.index)
            except ValueError:
                continue
            if dim.width and col_num <= self.template.max_col:
                ws.column_dimensions[dim.index].width = dim.width
        src_wb.close()
        # 表头（值+样式）
        _copy_row(src_ws, self.template.header_row, ws, 1, max_col=self.template.max_col)
        # 表头合并单元格
        for rg in src_ws.merged_cells.ranges:
            if rg.min_row - 1 == self.template.header_row:
                ws.merge_cells(
                    start_row=1, start_column=rg.min_col,
                    end_row=1, end_column=rg.max_col,
                )
        return wb, ws

    def _existing_codes(self, ws, material_col: int) -> set:
        codes = set()
        for row in ws.iter_rows(min_row=2, max_col=material_col + 1, values_only=True):
            v = row[material_col]
            if v is not None and str(v).strip():
                codes.add(normalize_code(str(v)))
        return codes

    def append_rows(self, output_path: str, rows: List,
                    log=None) -> Tuple[int, int, int]:
        """追加行到供应商 Excel。rows 元素可为 BomRow 或 str（仅编码行）。

        返回 (新增数, 跳过重复数, 仅编码新增数)。
        - BomRow：从 BOM 源文件复制整行（值+样式）
        - str：只在物料编码列写入该编码（BOM 未匹配时使用），样式取自模板首个数据行
        """
        global _LOG
        _LOG = log

        # 新格式分支：文件不存在 → 一律新建 5 列格式；
        # 已存在且表头带「材料/表面处理」标记 → 按 5 列格式续写并全文重排项次。
        if not os.path.exists(output_path):
            os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
            wb, ws = self._new_workbook_new_format()
            try:
                return self._write_new_format(wb, ws, output_path, rows, log=log)
            finally:
                wb.close()
        wb = openpyxl.load_workbook(output_path)
        ws = wb[wb.sheetnames[0]]
        if self._is_new_format_ws(ws):
            try:
                return self._write_new_format(wb, ws, output_path, rows, log=log)
            finally:
                wb.close()

        # ---------------- 旧格式（整行复制 BOM；对存量旧文件保持不变）----------------
        sheet_name = _sanitize_sheet_name(self.template.sheet_name)
        mat_col = self.template.material_col

        existing = self._existing_codes(ws, mat_col)
        added, skipped, code_only_added = 0, 0, 0

        # 源工作簿缓存（按文件路径）
        src_cache: Dict[str, openpyxl.Workbook] = {}
        style_wb = None  # 模板工作簿（仅编码行样式来源）
        try:
            next_row = ws.max_row + 1
            for row in rows:
                if isinstance(row, str):
                    code = normalize_code(row)
                    if not code or code in existing:
                        skipped += 1
                        continue
                    if style_wb is None:
                        style_wb = openpyxl.load_workbook(
                            self.template.source_path, data_only=False)
                    style_ws = style_wb[self.template.sheet_name]
                    # 模板首个数据行（表头下一行）作为仅编码行的样式骨架
                    _copy_style_row(style_ws, self.template.header_row + 1,
                                    ws, next_row, max_col=self.template.max_col)
                    cell = ws.cell(row=next_row, column=mat_col + 1)
                    cell.value = code
                    # 补项次/序号（已有最大项次 + 1）
                    index_col = self._find_index_col(style_ws)
                    ws.cell(row=next_row, column=index_col + 1).value = \
                        self._next_index(ws, index_col)
                    existing.add(code)
                    added += 1
                    code_only_added += 1
                    next_row += 1
                    continue
                code = normalize_code(row.code)
                if code in existing:
                    skipped += 1
                    continue
                if row.source_path not in src_cache:
                    src_cache[row.source_path] = openpyxl.load_workbook(
                        row.source_path, data_only=False)
                src_wb = src_cache[row.source_path]
                src_ws = src_wb[row.sheet_name]
                _copy_row(src_ws, row.row_index, ws, next_row,
                          max_col=self.template.max_col)
                existing.add(code)
                added += 1
                next_row += 1
        finally:
            for w in src_cache.values():
                w.close()
            if style_wb is not None:
                style_wb.close()

        wb.save(output_path)
        wb.close()
        return added, skipped, code_only_added

    # ------------------------------------------------------------ 新 5 列格式（v1.5.0）
    @staticmethod
    def _is_new_format_ws(ws) -> bool:
        """表头是否带「材料/表面处理」标记（旧格式整行复制文件不会出现该字面列名）。"""
        try:
            joined = ""
            for cell in ws[1]:
                if cell.value is not None:
                    joined += _norm_header(cell.value)
            return any(m in joined for m in _NEW_MARKERS)
        except Exception:
            return False

    def _new_workbook_new_format(self):
        """新建固定 5 列表头（项次｜图号\\物料编码｜零件名称｜材料/表面处理｜总数）。"""
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "BOM"
        header_font = Font(bold=True)
        fill = PatternFill(fill_type="solid", start_color="DDEBF7",
                           end_color="DDEBF7")
        widths = (8, 24, 20, 22, 10)
        for i, htext in enumerate(NEW_FORMAT_HEADERS, start=1):
            c = ws.cell(row=1, column=i, value=htext)
            c.font = header_font
            c.fill = fill
            c.border = Border(left=Side(style="thin"), right=Side(style="thin"),
                              top=Side(style="thin"), bottom=Side(style="thin"))
            c.alignment = Alignment(horizontal="center", vertical="center")
            ws.column_dimensions[get_column_letter(i)].width = widths[i - 1]
        ws.freeze_panes = "A2"
        return wb, ws

    @staticmethod
    def _cell_border(cell) -> None:
        thin = Side(style="thin")
        cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)

    def _write_new_format(self, wb, ws, output_path: str, rows: List,
                          log=None) -> Tuple[int, int, int]:
        """按 5 列新格式重建全表：读已有行 → 按编码去重追加 → 全文项次 1..N 重排。

        返回 (新增数, 跳过重复数, 仅编码新增数)。调用方负责 wb.close()。
        """
        # 续写早期「材料+表面处理」表头文件时，把第 4 列表头规范为「材料/表面处理」
        try:
            h4 = ws.cell(row=1, column=4).value
            if h4 is not None and _norm_header(h4) == _norm_header("材料+表面处理"):
                ws.cell(row=1, column=4).value = NEW_FORMAT_HEADERS[3]
        except Exception:
            pass
        records: List[dict] = []
        seen = set()
        # 1) 读已有行（保持原有顺序；编码统一归一化比较）
        for r0 in range(1, ws.max_row):
            code = ws.cell(row=r0 + 1, column=2).value
            if code is None or not str(code).strip():
                continue
            n = normalize_code(str(code))
            if n in seen:
                continue
            seen.add(n)
            records.append({
                "code": str(code).strip(),
                "name": ws.cell(row=r0 + 1, column=3).value or "",
                "matsurf": ws.cell(row=r0 + 1, column=4).value or "",
                "qty": ws.cell(row=r0 + 1, column=5).value,
            })
        added = skipped = code_only = 0
        src_cache: Dict[str, openpyxl.Workbook] = {}
        hdr_cache: Dict[tuple, tuple] = {}
        mach_cache: Dict[tuple, dict] = {}
        try:
            for item in rows:
                if isinstance(item, str):
                    code = normalize_code(item)
                    if not code or code in seen:
                        skipped += 1
                        continue
                    seen.add(code)
                    records.append({"code": code, "name": "", "matsurf": "", "qty": None})
                    code_only += 1
                    added += 1
                    continue
                # BomRow：按源 BOM 文件动态定位字段列并取值
                key = (item.source_path, item.sheet_name)
                if key not in hdr_cache:
                    info = None
                    if item.source_path and os.path.exists(item.source_path):
                        try:
                            ws_src = src_cache.setdefault(
                                item.source_path,
                                openpyxl.load_workbook(item.source_path, data_only=True))
                            if item.sheet_name in ws_src.sheetnames:
                                hr, fields = _sheet_field_map(ws_src[item.sheet_name])
                                info = (hr, fields)
                        except Exception as e:
                            _log(f"读取 BOM 源失败 {item.source_path}: {e}")
                    hdr_cache[key] = info
                info = hdr_cache[key]
                if info and info[0] is not None:
                    ws_src = src_cache[item.source_path]
                    rec = _extract_new_row(
                        ws_src[item.sheet_name], info[0], info[1],
                        item.row_index, mach_cache.setdefault(key, {}))
                else:
                    rec = {}
                code = rec.get("code") or normalize_code(item.code)
                if not code or normalize_code(code) in seen:
                    skipped += 1
                    continue
                seen.add(normalize_code(code))
                qty = rec.get("qty")
                if isinstance(qty, str):
                    s = qty.strip()
                    if s.replace(".", "", 1).isdigit():
                        qty = float(s) if "." in s else int(s)
                records.append({
                    "code": code,
                    "name": rec.get("name", ""),
                    "matsurf": rec.get("matsurf", ""),
                    "qty": qty,
                })
                added += 1
        finally:
            for w in src_cache.values():
                try:
                    w.close()
                except Exception:
                    pass
        # 2) 清空数据行并全文重排（项次 1..N）
        if ws.max_row >= 2:
            ws.delete_rows(2, ws.max_row - 1)
        for i, rec in enumerate(records, start=1):
            r = i + 1
            vals = [i, rec["code"], rec["name"], rec["matsurf"], rec["qty"]]
            for c, v in enumerate(vals, start=1):
                cell = ws.cell(row=r, column=c, value=v)
                self._cell_border(cell)
                cell.alignment = Alignment(
                    horizontal="center" if c in (1, 5) else "left",
                    vertical="center")
        wb.save(output_path)
        if added:
            _log(f"供应商 Excel（5 列新格式）已更新: {output_path}"
                 f"（新增 {added} 行，跳过重复 {skipped} 行）")
        return added, skipped, code_only
