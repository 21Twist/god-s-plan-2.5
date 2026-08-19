# -*- coding: utf-8 -*-
"""资料库搜索与复制：移植自 FileTool.Wpf.Services.FileCopyService。

在资料库文件夹（含各项目子文件夹）中按物料编码模糊匹配文件：
- 匹配规则：文件名去掉空格后包含（去掉空格后的）物料编码，不区分大小写
- 支持类型：dwg / pdf / stp / step / dxf / xlsx / xls
- 复制到供应商文件夹（跳过目标目录自身、已存在的文件）
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from .bom_service import normalize_code

# 支持的文件类型（用户要求：pdf/excel 等资料 + 原版图纸类型）
SUPPORTED_EXTENSIONS = {".dwg", ".pdf", ".stp", ".step", ".dxf", ".xlsx", ".xls"}

LogFn = Optional[Callable[[str], None]]


@dataclass
class FileHit:
    path: str
    name: str
    size: int


@dataclass
class CopyResult:
    copied: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    not_found: List[str] = field(default_factory=list)

    @property
    def copied_count(self) -> int:
        return len(self.copied)


def _is_within(path: str, folder: str) -> bool:
    """path 是否位于 folder 之下（大小写不敏感）。"""
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(folder)]) == os.path.abspath(folder)
    except ValueError:
        return False


def build_code_file_map(library_folder: str, codes: List[str],
                        exclude_folder: Optional[str] = None,
                        log: LogFn = None) -> Dict[str, List[FileHit]]:
    """一次遍历资料库，返回 {物料编码: [FileHit]}。

    codes 会被去重并归一化；遍历过程每 5000 个文件输出一次进度日志，
    无法访问的目录会跳过并记日志（避免静默卡死）。
    """
    norm_codes = list(dict.fromkeys(normalize_code(c) for c in codes if c))
    result: Dict[str, List[FileHit]] = {c: [] for c in norm_codes}
    if not library_folder or not os.path.isdir(library_folder) or not norm_codes:
        return result
    exclude = os.path.abspath(exclude_folder) if exclude_folder else None
    norm_set = set(norm_codes)
    scanned = 0

    def onerror(err: OSError) -> None:
        if log:
            log(f"  跳过无法访问的目录: {err}")

    for root, dirs, files in os.walk(library_folder, onerror=onerror):
        # 跳过供应商文件夹自身（避免把已复制的文件又当来源）
        if exclude and _is_within(root, exclude):
            dirs[:] = []
            continue
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext not in SUPPORTED_EXTENSIONS:
                continue
            scanned += 1
            nname = normalize_code(name)
            for c in norm_set:
                if c in nname:
                    full = os.path.join(root, name)
                    try:
                        size = os.path.getsize(full)
                    except OSError:
                        size = 0
                    result[c].append(FileHit(path=full, name=name, size=size))
        if scanned % 5000 == 0 and scanned > 0 and log:
            log(f"  资料库扫描中…已检查 {scanned} 个文件")
    return result


def search_files(library_folder: str, code: str,
                 exclude_folder: Optional[str] = None) -> List[FileHit]:
    """在资料库文件夹递归搜索匹配物料编码的文件，返回命中列表。"""
    m = build_code_file_map(library_folder, [code], exclude_folder=exclude_folder)
    return m.get(normalize_code(code), [])


def copy_files(library_folder: str, code: str, target_folder: str,
               exclude_folder: Optional[str] = None,
               overwrite: bool = False) -> CopyResult:
    """搜索并复制匹配文件到目标文件夹。返回复制/跳过清单。"""
    result = CopyResult()
    if not target_folder:
        return result
    try:
        os.makedirs(target_folder, exist_ok=True)
    except OSError:
        return result

    for hit in search_files(library_folder, code, exclude_folder=exclude_folder):
        target = os.path.join(target_folder, hit.name)
        try:
            if os.path.exists(target):
                if overwrite:
                    shutil.copy2(hit.path, target)
                    result.copied.append(target)
                else:
                    result.skipped.append(target)
            else:
                shutil.copy2(hit.path, target)
                result.copied.append(target)
        except OSError as e:
            result.not_found.append(f"{hit.name} ({e})")
    return result
