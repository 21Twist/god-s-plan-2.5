# -*- coding: utf-8 -*-
"""PDF 图纸批量识别：把 PDF 逐页渲染为高清图片。

设计要点
- 用 PyMuPDF(fitz) 把 PDF 每页按指定 dpi 重新渲染为 PNG。
  矢量 PDF 按 dpi 重画，位图扫描件受源文件物理分辨率限制。
- 默认 300 dpi（A4 ≈ 2480x3508 像素），与 CZUR 实拍同量级，YOLO/Paddle 可直接识别。
- 支持 dpi 档位策略：高 dpi 渲染更清晰，但文件更大、更慢；可对个别页自动升档。
"""
from __future__ import annotations

import os
import time


# 渲染 dpi 档位：默认 300；识别失败/不稳时可升档
DPI_TIERS = [300, 400, 600]


def _dpi_matrix(dpi: int):
    import fitz  # PyMuPDF；仅在真正解析 PDF 时导入，避免模块导入即报错
    scale = dpi / 72.0  # PyMuPDF 以 72dpi 为 100%
    return fitz.Matrix(scale, scale)


def page_count(pdf_path: str) -> int:
    """返回 PDF 页数（不渲染）。"""
    import fitz
    doc = fitz.open(pdf_path)
    try:
        return doc.page_count
    finally:
        doc.close()


def render_page(pdf_path: str, page_index: int, out_path: str,
                dpi: int = 300) -> dict:
    """渲染 PDF 第 page_index 页(0起)为 PNG，返回 {path, w, h, dpi, ok, error}。"""
    import fitz
    doc = fitz.open(pdf_path)
    try:
        page = doc[page_index]
        pix = page.get_pixmap(matrix=_dpi_matrix(dpi), alpha=False)
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        pix.save(out_path)
        return {"path": out_path, "w": pix.width, "h": pix.height,
                "dpi": dpi, "ok": True, "error": None}
    except Exception as e:
        return {"path": out_path, "w": 0, "h": 0, "dpi": dpi,
                "ok": False, "error": str(e)}
    finally:
        doc.close()


def render_all_pages(pdf_path: str, out_dir: str, base: str = "page",
                     dpi: int = 300, log=None) -> list:
    """把 PDF 全部页渲染为 PNG，返回每页 dict 列表。

    约定文件名：{base}_pNNN_d{DPI}.png（NNN=页码 1 起，补零）。
    """
    def out(m):
        if log:
            log(m)
    n = page_count(pdf_path)
    out(f"PDF 共 {n} 页，按 {dpi}dpi 渲染…")
    results = []
    for i in range(n):
        name = f"{base}_p{i + 1:03d}_d{dpi}.png"
        path = os.path.join(out_dir, name)
        r = render_page(pdf_path, i, path, dpi=dpi)
        if r["ok"]:
            out(f"  第 {i + 1}/{n} 页: {r['w']}x{r['h']}px")
        else:
            out(f"  第 {i + 1}/{n} 页渲染失败: {r['error']}")
        results.append(r)
    return results


def render_page_auto_dpi(pdf_path: str, page_index: int, out_dir: str,
                         base: str, log=None) -> dict:
    """渲染单页，遇清晰度不足可自动升 dpi 重试（预留策略，待实测校准）。"""
    def out(m):
        if log:
            log(m)
    import src.orientation.rectify as rt
    last = None
    for dpi in DPI_TIERS:
        name = f"{base}_p{page_index + 1:03d}_d{dpi}.png"
        path = os.path.join(out_dir, name)
        r = render_page(pdf_path, page_index, path, dpi=dpi)
        if not r["ok"]:
            last = r
            continue
        # 校验这一页是否"可识别"：渲染后检测是否有图纸外框/编码框（用检测器）。
        # 若检出框数量异常低，则升档重渲。此逻辑待真实 PDF 实测校准后启用。
        # （当前先返回第一个成功渲染的结果，避免无谓重渲。）
        return r
    return last or {"path": "", "w": 0, "h": 0, "dpi": 0, "ok": False,
                    "error": "所有 dpi 档位渲染失败"}


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 2:
        print("用法: python pdf_service.py <pdf路径> [dpi]")
        sys.exit(1)
    pdf = sys.argv[1]
    dpi = int(sys.argv[2]) if len(sys.argv) > 2 else 300
    out_dir = os.path.join(os.path.dirname(os.path.abspath(pdf)), "_pdf_pages")
    t0 = time.perf_counter()
    res = render_all_pages(pdf, out_dir, dpi=dpi, log=print)
    print(f"共 {len(res)} 页，耗时 {time.perf_counter() - t0:.1f}s")
    for r in res:
        print(f"  p{r.get('path', '')} {'OK' if r['ok'] else r['error']}")
