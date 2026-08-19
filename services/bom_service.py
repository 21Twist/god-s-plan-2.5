# -*- coding: utf-8 -*-
"""BOM 解析服务：移植自 FileTool.Wpf.Services.BomService（NPOI → openpyxl/xlrd）。

- 递归扫描文件夹（支持年份筛选：文件夹名包含年份）
- 在所有 sheet 前 100 行内定位"图号/物料编码"类表头
- 提取物料编码（支持合并单元格）
- 按编码查找
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable, List, Optional

# 支持的物料编码表头名称（与 C# 版一致）
MATERIAL_HEADERS = [
    "图号/物料编码",
    "图号",
    "物料编码",
    "物料编号",
    "料号",
    "零件编号",
    "零件号",
]

EXCEL_EXTENSIONS = {".xlsx", ".xls"}

LogFn = Optional[Callable[[str], None]]


def _normalize(text) -> str:
    """表头归一化：去空格/换行、全角斜杠转半角（与 C# NormalizeHeaderText 一致）。"""
    if text is None:
        return ""
    return (
        str(text)
        .replace(" ", "")
        .replace("\u3000", "")
        .replace("\r", "")
        .replace("\n", "")
        .replace("\t", "")
        .replace("／", "/")
        .replace("\\", "/")
        .replace("＼", "/")
        .strip()
    )


def normalize_code(code: str) -> str:
    """物料编码归一化：去空格、大写（用于比较/文件名匹配）。"""
    return (code or "").replace(" ", "").upper()


# ---------------------------------------------------------------- sheet 读取适配
class _XlsxSheet:
    """openpyxl sheet 适配（0 基行列 + 合并单元格取值）。"""

    def __init__(self, ws):
        self.ws = ws
        self.name = ws.title
        self.nrows = ws.max_row
        self.ncols = ws.max_column
        self._merged = list(ws.merged_cells.ranges)

    def cell(self, r: int, c: int):
        if r >= self.nrows or c >= self.ncols:
            return None
        v = self.ws.cell(row=r + 1, column=c + 1).value
        if v is not None and str(v).strip() != "":
            return v
        for rg in self._merged:
            if rg.min_row - 1 <= r <= rg.max_row - 1 and rg.min_col - 1 <= c <= rg.max_col - 1:
                return self.ws.cell(row=rg.min_row, column=rg.min_col).value
        return v


class _XlsSheet:
    """xlrd sheet 适配（.xls）。"""

    def __init__(self, sh):
        self.sh = sh
        self.name = sh.name
        self.nrows = sh.nrow
        self.ncols = sh.ncol
        self._merged = list(getattr(sh, "merged_cells", []) or [])

    def cell(self, r: int, c: int):
        if r >= self.nrows or c >= self.ncols:
            return None
        v = self.sh.cell_value(r, c)
        if v not in (None, ""):
            return v
        for (rlo, rhi, clo, chi) in self._merged:
            if rlo <= r <= rhi and clo <= c <= chi:
                return self.sh.cell_value(rlo, clo)
        return v


def _open_sheets(path: str):
    """按扩展名打开 Excel，返回 (sheets, workbook)。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(path, data_only=True)
        return [_XlsxSheet(wb[sn]) for sn in wb.sheetnames], wb
    if ext == ".xls":
        try:
            import xlrd
        except ImportError:
            raise RuntimeError("未安装 xlrd，无法读取 .xls 文件（pip install xlrd）")
        book = xlrd.open_workbook(path)
        return [_XlsSheet(book.sheet_by_index(i)) for i in range(book.nsheets)], book
    raise RuntimeError(f"不支持的文件格式: {ext}")


# ---------------------------------------------------------------- 数据模型
@dataclass
class BomTemplate:
    """BOM 模板（第一个命中的表头所在位置），用于生成供应商 Excel。"""

    source_path: str
    sheet_name: str
    header_row: int  # 0 基
    material_col: int  # 0 基
    max_col: int = 0


@dataclass
class BomRow:
    code: str
    source_path: str
    sheet_name: str
    row_index: int  # 0 基


# ---------------------------------------------------------------- 主服务
class BomService:
    def __init__(self):
        self.rows: List[BomRow] = []
        self.template: Optional[BomTemplate] = None

    # ---- 文件夹扫描（年份筛选，移植自 C# GetExcelFilesFromDirectory）----
    def scan_excel_files(self, directory_path: str, year_filter: str = "全部",
                         log: LogFn = None) -> List[str]:
        def out(msg):
            if log:
                log(msg)

        excel_files: List[str] = []
        folders_to_scan: List[str] = []
        filter_by_year = year_filter not in ("", "全部")

        root_name = os.path.basename(directory_path.rstrip("\\/")) or directory_path
        if not filter_by_year or (root_name and year_filter.lower() in root_name.lower()):
            folders_to_scan.append(directory_path)
            out(f"扫描当前文件夹: {root_name}")

        try:
            for entry in sorted(os.listdir(directory_path)):
                sub = os.path.join(directory_path, entry)
                if not os.path.isdir(sub):
                    continue
                if filter_by_year:
                    if year_filter.lower() in entry.lower():
                        folders_to_scan.append(sub)
                        out(f"找到目标文件夹: {entry}")
                else:
                    folders_to_scan.append(sub)
        except OSError as e:
            out(f"访问根目录失败: {e}")

        out(f"找到 {len(folders_to_scan)} 个文件夹，开始递归扫描...")
        scanned = 0
        while folders_to_scan:
            current = folders_to_scan.pop(0)
            scanned += 1
            try:
                for entry in sorted(os.listdir(current)):
                    full = os.path.join(current, entry)
                    if os.path.isfile(full) and os.path.splitext(entry)[1].lower() in EXCEL_EXTENSIONS:
                        excel_files.append(full)
                    elif os.path.isdir(full):
                        folders_to_scan.append(full)
            except OSError:
                pass
            if scanned % 20 == 0:
                out(f"已扫描 {scanned} 个文件夹，找到 {len(excel_files)} 个 Excel 文件")
        return excel_files

    # ---- 解析 ----
    def load_files(self, paths: List[str], log: LogFn = None) -> int:
        self.rows = []
        self.template = None
        total = 0
        for path in paths:
            try:
                n = self.load_excel_file(path)
                total += n
                if log:
                    log(f"解析 {os.path.basename(path)}: 提取 {n} 条物料编码")
            except Exception as e:
                if log:
                    log(f"跳过 {os.path.basename(path)}: {e}")
        return total

    def load_excel_file(self, path: str) -> int:
        sheets, _ = _open_sheets(path)
        header = self._find_header(sheets)
        if header is None:
            return 0
        sheet, header_row = header
        mat_col = self._find_column_index(sheet, header_row, MATERIAL_HEADERS)
        if mat_col < 0:
            return 0

        if self.template is None:
            self.template = BomTemplate(
                source_path=path,
                sheet_name=sheet.name,
                header_row=header_row,
                material_col=mat_col,
                max_col=header_row_max_col(sheet, header_row),
            )

        count = 0
        for i in range(header_row + 1, sheet.nrows):
            code = sheet.cell(i, mat_col)
            if code is None:
                continue
            code = str(code).strip()
            if not code:
                continue
            self.rows.append(BomRow(code=code, source_path=path,
                                    sheet_name=sheet.name, row_index=i))
            count += 1
        return count

    # ---- 查找 ----
    def find_by_code(self, code: str) -> List[BomRow]:
        value = normalize_code(code)
        return [r for r in self.rows if normalize_code(r.code) == value]

    # ---- 表头定位 ----
    @staticmethod
    def _find_header(sheets):
        for sheet in sheets:
            max_scan = min(100, sheet.nrows)
            for i in range(max_scan):
                if BomService._find_column_index(sheet, i, MATERIAL_HEADERS) >= 0:
                    return sheet, i
        return None

    @staticmethod
    def _find_column_index(sheet, row_idx: int, candidates) -> int:
        ncols = sheet.ncols
        for c in range(ncols):
            text = _normalize(sheet.cell(row_idx, c))
            if not text:
                continue
            for cand in candidates:
                if _normalize(cand) in text:
                    return c
        return -1


def header_row_max_col(sheet, row_idx: int) -> int:
    """表头行最后一个有内容的列（1 基，用于输出列宽）。"""
    last = 0
    for c in range(sheet.ncols):
        if sheet.cell(row_idx, c) is not None:
            last = c + 1
    return last
