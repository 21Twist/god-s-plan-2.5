# -*- coding: utf-8 -*-
"""PDF 图纸批量识别：把 PDF 逐页变成可供检测/OCR 的 PNG。

设计要点（2026-08-21 真实理光扫描件校准）
- 扫描 PDF（每页一张大图，如 RICOH 复合机）优先**抽取嵌入原图**并按页旋转摆正，
  避免把 ~200dpi 位图插值放大到 300dpi（更慢、更糊、识别率不变）。
- 矢量 PDF / 抽原图失败时，再按 300dpi 用 PyMuPDF 渲染。
- dpi 升档（400/600）对扫描件无效（清晰度受源图物理分辨率限制），默认不开。
"""
from __future__ import annotations

import os
import time


# 渲染 dpi 档位：仅矢量 PDF 或抽原图失败时使用；扫描件不要升档
DPI_TIERS = [300, 400, 600]


def _open_pdf(pdf_path: str):
    import pymupdf
    return pymupdf.open(pdf_path)


def page_count(pdf_path: str) -> int:
    """返回 PDF 页数（不渲染）。"""
    doc = _open_pdf(pdf_path)
    try:
        return doc.page_count
    finally:
        doc.close()


def _rotate_png_clockwise(path: str, degrees: int) -> tuple:
    """把 PNG 顺时针旋转 90 的倍数，返回 (w, h)。"""
    import cv2
    img = cv2.imread(path)
    if img is None:
        return 0, 0
    k = (int(degrees) // 90) % 4
    if k == 1:
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    elif k == 2:
        img = cv2.rotate(img, cv2.ROTATE_180)
    elif k == 3:
        img = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)
    if k:
        cv2.imwrite(path, img)
    h, w = img.shape[:2]
    return w, h


def _try_extract_native(page, out_path: str) -> dict | None:
    """扫描件：抽最大嵌入图。覆盖不足或图太小则返回 None，交给 300dpi 渲染。"""
    import pymupdf
    infos = page.get_image_info(xrefs=True) or []
    if not infos:
        return None
    page_area = max(float(page.rect.width * page.rect.height), 1.0)
    best = None
    best_area = 0.0
    for info in infos:
        bbox = info.get("bbox")
        if not bbox:
            continue
        x0, y0, x1, y1 = bbox
        area = max(0.0, (x1 - x0) * (y1 - y0))
        if area > best_area:
            best_area = area
            best = info
    if best is None:
        return None
    cover = best_area / page_area
    w, h = int(best.get("width") or 0), int(best.get("height") or 0)
    # 必须是几乎铺满整页的大图，才视为扫描件；否则当矢量页渲染
    if cover < 0.80 or min(w, h) < 800:
        return None
    xref = best.get("xref")
    if not xref:
        return None
    pix = pymupdf.Pixmap(page.parent, xref)
    try:
        if pix.n - pix.alpha > 3:  # CMYK
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        pix.save(out_path)
    finally:
        pix = None
    rot = int(page.rotation or 0) % 360
    ow, oh = _rotate_png_clockwise(out_path, rot) if rot else (w, h)
    if ow <= 0:
        return None
    return {"path": out_path, "w": ow, "h": oh, "dpi": 0,
            "source": "native", "ok": True, "error": None}


def render_page(pdf_path: str, page_index: int, out_path: str,
                dpi: int = 300) -> dict:
    """按 dpi 渲染 PDF 第 page_index 页(0起)为 PNG。矢量页用；扫描件请走 export_page。"""
    import pymupdf
    doc = pymupdf.open(pdf_path)
    try:
        page = doc[page_index]
        scale = dpi / 72.0
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        pix.save(out_path)
        return {"path": out_path, "w": pix.width, "h": pix.height,
                "dpi": dpi, "source": "render", "ok": True, "error": None}
    except Exception as e:
        return {"path": out_path, "w": 0, "h": 0, "dpi": dpi,
                "source": "render", "ok": False, "error": str(e)}
    finally:
        doc.close()


def export_page(pdf_path: str, page_index: int, out_path: str,
                dpi: int = 300) -> dict:
    """导出一页：扫描件抽原图，否则 300dpi 渲染。"""
    doc = _open_pdf(pdf_path)
    try:
        native = _try_extract_native(doc[page_index], out_path)
        if native and native.get("ok"):
            return native
    except Exception:
        pass
    finally:
        doc.close()
    return render_page(pdf_path, page_index, out_path, dpi=dpi)


def render_all_pages(pdf_path: str, out_dir: str, base: str = "page",
                     dpi: int = 300, log=None) -> list:
    """把 PDF 全部页导出为 PNG，返回每页 dict 列表。

    约定文件名：{base}_pNNN.png（NNN=页码 1 起，补零）。
    扫描件抽原图，矢量页按 dpi 渲染。
    """
    def out(m):
        if log:
            log(m)
    import pymupdf
    doc = pymupdf.open(pdf_path)
    try:
        n = doc.page_count
        out(f"PDF 共 {n} 页，扫描件抽原图 / 其余按 {dpi}dpi 渲染…")
        results = []
        for i in range(n):
            name = f"{base}_p{i + 1:03d}.png"
            path = os.path.join(out_dir, name)
            r = None
            try:
                r = _try_extract_native(doc[i], path)
            except Exception:
                r = None
            if not (r and r.get("ok")):
                r = render_page(pdf_path, i, path, dpi=dpi)
            if r["ok"]:
                src = "原图" if r.get("source") == "native" else f"{r.get('dpi')}dpi"
                out(f"  第 {i + 1}/{n} 页: {r['w']}x{r['h']}px（{src}）")
            else:
                out(f"  第 {i + 1}/{n} 页导出失败: {r['error']}")
            results.append(r)
        return results
    finally:
        doc.close()


def render_page_auto_dpi(pdf_path: str, page_index: int, out_dir: str,
                         base: str, log=None) -> dict:
    """兼容旧接口：优先抽原图，失败再 300dpi。扫描件不要升档。"""
    def out(m):
        if log:
            log(m)
    name = f"{base}_p{page_index + 1:03d}.png"
    path = os.path.join(out_dir, name)
    r = export_page(pdf_path, page_index, path, dpi=300)
    if r.get("ok"):
        out(f"第 {page_index + 1} 页导出: {r['w']}x{r['h']} "
            f"source={r.get('source')}")
    return r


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
        print(f"  {r.get('path', '')} {'OK' if r['ok'] else r['error']}")
