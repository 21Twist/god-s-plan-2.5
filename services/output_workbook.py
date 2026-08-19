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
from openpyxl.utils import column_index_from_string

from .bom_service import BomRow, BomTemplate, normalize_code

_LOG = None


def _log(msg: str) -> None:
    if _LOG:
        _LOG(msg)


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

        sheet_name = _sanitize_sheet_name(self.template.sheet_name)
        mat_col = self.template.material_col

        if os.path.exists(output_path):
            wb = openpyxl.load_workbook(output_path)
            ws = wb[wb.sheetnames[0]]
        else:
            os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
            wb, ws = self._new_workbook(sheet_name)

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
