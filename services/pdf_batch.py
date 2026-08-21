# -*- coding: utf-8 -*-
"""PDF 图纸批量识别扫描器。

把 PDF 每页渲染出的图，逐页复用「转正 → YOLO 检测 → OCR → BOM 匹配」管线，
返回每页的识别结果列表。识别命中 BOM 的页码由调用方（app）负责实际归集，
本模块只做"逐页扫描 + 汇总"，保持关注点分离、便于测试。
"""
from __future__ import annotations

import os


def scan_page_image(image_path: str, page_no: int, result_dir: str,
                    ocr_backend: str = "paddle", log=None) -> dict:
    """对单张 PDF 页图（已渲染为 PNG）执行 检测 + OCR + BOM 匹配判断。

    返回 dict（供前端逐页渲染）：
      page        页码(1起)
      image_url   该页原图（用于大图预览）
      annotated   标注图（用于预览检出框）
      scanned     bool，是否成功检出并识别出编码
      code        识别编码（可能为 ""）
      raw         识别原始文本
      candidates  候选编码列表
      conf        编码框置信度（检出时）
      success     该页处理是否无异常
      error       异常信息（无则为 None）
    """
    def out(m):
        if log:
            log(m)
    base = os.path.splitext(os.path.basename(image_path))[0]
    import services.scanner_service as sc
    try:
        img, rectified, dets, result_path = sc._detect_and_annotate(
            image_path, result_dir, log=out)
        confs = [round(float(d["conf"]), 4) for d in dets]
        ocr_res = sc._ocr_with_plugin(rectified, dets, log=out,
                                      ocr_backend=ocr_backend) or {}
        code = ocr_res.get("text") or ""
        return {
            "page": page_no,
            "image_url": os.path.basename(image_path),
            "annotated": os.path.basename(result_path) if result_path else None,
            "scanned": bool(code),
            "code": code,
            "raw": ocr_res.get("raw") or "",
            "candidates": ocr_res.get("candidates") or [],
            "conf": confs[0] if confs else None,
            "success": True,
            "error": None,
        }
    except Exception as e:
        out(f"第 {page_no} 页处理异常: {e}")
        return {
            "page": page_no,
            "image_url": os.path.basename(image_path),
            "annotated": None,
            "scanned": False,
            "code": "", "raw": "", "candidates": [], "conf": None,
            "success": False, "error": str(e),
        }


def scan_pdf_pages(pdf_path: str, page_images: list, result_dir: str,
                   ocr_backend: str = "paddle", log=None, on_page=None) -> list:
    """逐页扫描 PDF，返回每页结果列表（顺序与页面一致）。

    参数：
      pdf_path     PDF 路径（仅供日志）
      page_images  已渲染的每页 PNG 路径列表（长度=页数，顺序=页码）
      result_dir   标注图输出目录
      on_page      每页处理完成后的回调 `on_page(page_result, index)`，
                   用于实时刷新进度（可选）。
    """
    def out(m):
        if log:
            log(m)
    out(f"开始逐页识别（共 {len(page_images)} 页）…")
    results = []
    for i, img_path in enumerate(page_images, start=1):
        out(f"—— 第 {i}/{len(page_images)} 页 ——")
        res = scan_page_image(img_path, i, result_dir,
                              ocr_backend=ocr_backend, log=out)
        if res["scanned"]:
            out(f"  第{i}页识别: {res['code']!r} (conf={res['conf']})")
        else:
            out(f"  第{i}页未识别到编码"
                + (f"（{res['error']}）" if res["error"] else ""))
        results.append(res)
        if on_page:
            on_page(res, i)
    return results
