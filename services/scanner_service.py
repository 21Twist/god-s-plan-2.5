# -*- coding: utf-8 -*-
"""扫码服务：CZUR 一键拍照识别 + 上传图片识别。

【v3 回滚】恢复为"每次拍照新建连接"的可靠流程（原版行为）：
- 每次调用：新建 CZURClient → 连4个服务器 → 初始化 → 打开摄像头 → 拍照/OCR → 关闭
- 不再复用连接（避免插件对长连接的隐性限制导致 Connection timed out）
- 保留：清晰中文错误信息、YOLO 检测器缓存（与连接无关的纯提速）、中文路径警告（在 app.py）
"""
from __future__ import annotations

import os
import sys
import threading
from typing import Callable, Optional

import numpy as np

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.czur_capture import (  # noqa: E402
    MAT_REL,
    WEIGHTS,
    capture_and_detect,
    imread_unicode,
    imwrite_unicode,
)
from src.czur_client import CZURClient  # noqa: E402
from src.inverse import map_detections  # noqa: E402
from src.ocr import ocr_material_code  # noqa: E402
from src.orientation.rectify import rectify_image  # noqa: E402
from src.postprocess import filter_detections  # noqa: E402
from src.visualize import draw_boxes  # noqa: E402
from src.yolo_utils.inference import MaterialCodeDetector  # noqa: E402

LICENSE_FILE = os.path.join(PROJECT_ROOT, "czur_license.txt")

LogFn = Optional[Callable[[str], None]]

# ---------------------------------------------------------------- YOLO 检测器缓存
# 模型加载约 1~2 秒，复用单例省去每次拍照的加载开销（与连接流程无关）
_detector = None
_detector_lock = threading.Lock()


def _get_detector():
    global _detector
    if _detector is None:
        with _detector_lock:
            if _detector is None:
                _detector = MaterialCodeDetector(WEIGHTS)
    return _detector


def capture_scan(input_dir: str, result_dir: str, log: LogFn = None,
                 ocr_backend: str = "plugin") -> dict:
    """CZUR 一键拍照 + 检测 + OCR。

    每次调用都新建连接（回滚）：连接 → 初始化 → 打开摄像头 → 拍照 → 检测 → OCR → 关闭。
    ocr_backend: "plugin"=CZUR 插件 OCR；"paddle"=本地 PaddleOCR（拍照仍走插件，识别不依赖插件）。
    """
    return capture_and_detect(input_dir, result_dir, log=log, ocr_backend=ocr_backend)


def _ocr_with_plugin(rectified, dets, log: LogFn = None,
                     ocr_backend: str = "plugin") -> Optional[dict]:
    """识别编码区域。ocr_backend="rapid" 走本地 RapidOCR(onnxruntime)；
    "paddle" 走本地 PaddleOCR（无需插件连接）；
    否则用 CZUR 插件 OCR（每次新建连接：连接 → 初始化 → 打开设备 → OCR）。"""
    def out(msg):
        if log:
            log(msg)

    if ocr_backend == "rapid":
        try:
            from src.ocr import rapid_material_code
            hh, ww = rectified.shape[:2]
            if dets:
                xyxy = np.asarray(dets[0]["xyxy"], np.float64)
            else:
                xyxy = np.array([MAT_REL[0] * ww, MAT_REL[1] * hh,
                                 MAT_REL[2] * ww, MAT_REL[3] * hh])
            ocr_res = rapid_material_code(rectified, xyxy)
            out(f"编码识别 (RapidOCR): {ocr_res.get('text')!r}" +
                ("" if ocr_res.get("text") else f" (raw={ocr_res.get('raw')!r})"))
            return ocr_res
        except Exception as e:
            out(f"RapidOCR 识别失败: {e}")
            return None

    if ocr_backend == "paddle":
        try:
            from src.ocr import paddle_material_code
            hh, ww = rectified.shape[:2]
            if dets:
                xyxy = np.asarray(dets[0]["xyxy"], np.float64)
            else:
                xyxy = np.array([MAT_REL[0] * ww, MAT_REL[1] * hh,
                                 MAT_REL[2] * ww, MAT_REL[3] * hh])
            ocr_res = paddle_material_code(rectified, xyxy)
            out(f"编码识别 (PaddleOCR): {ocr_res.get('text')!r}" +
                ("" if ocr_res.get("text") else f" (raw={ocr_res.get('raw')!r})"))
            return ocr_res
        except Exception as e:
            out(f"PaddleOCR 识别失败: {e}")
            return None

    try:
        with open(LICENSE_FILE, encoding="utf-8") as f:
            license_key = f.read().strip()
    except OSError:
        license_key = ""
    hh, ww = rectified.shape[:2]
    c = CZURClient(timeout=15)
    try:
        c.connect_all()
        r = c.initialize(license_key)
        if r.get("error") != 0:
            out(f"初始化失败 error={r.get('error')}（检查 czur_license.txt 与插件服务）")
            return None
        out("初始化成功")
        r = c.open_device(index=0)
        if r.get("error") != 0:
            code = r.get("error")
            out(f"打开摄像头失败 error={code}")
            # error=13 表示未检测到扫描仪设备（插件日志: no devices were detected）
            msg = ("未检测到扫描仪设备：请检查扫描仪 USB 连接与电源"
                   if code == 13 else
                   f"打开摄像头失败(error={code})：设备被占用或未就绪，请关闭 CZURScanner / Demo 页面")
            out(msg)
            return None
        out("摄像头已打开")
        if dets:
            xyxy = np.asarray(dets[0]["xyxy"], np.float64)
        else:
            xyxy = np.array([MAT_REL[0] * ww, MAT_REL[1] * hh,
                             MAT_REL[2] * ww, MAT_REL[3] * hh])
        ocr_res = ocr_material_code(rectified, xyxy, c)
        out(f"编码识别: {ocr_res['text']!r}（插件OCR）")
        return ocr_res
    except Exception as e:
        out(f"编码识别失败: {e}")
        return None
    finally:
        try:
            c.close()
        except Exception:
            pass


def _detect_and_annotate(image_path: str, result_dir: str,
                         log: LogFn = None) -> dict:
    """对图片执行 转正 → YOLO 检测 → 画标注图。返回 (img, rectified, dets, result_path)。"""
    def out(msg):
        if log:
            log(msg)

    img = imread_unicode(image_path)
    if img is None:
        raise RuntimeError(f"无法读取图片: {image_path}")
    r = rectify_image(img)
    hh, ww = r.rectified.shape[:2]
    out(f"转正: ok={r.success} k={r.orient_k} {ww}x{hh}")
    if not r.success or min(ww, hh) < 200 or max(ww, hh) / max(min(ww, hh), 1) > 25:
        out("警告: 未检测到完整图纸外框（图纸可能未放好），检出结果可能为空")
    det = _get_detector()
    raw = det.predict(r.rectified)
    dets = filter_detections(raw, *r.rectified.shape[:2])
    dets = map_detections(dets, r.inv_M)
    out(f"检测完成: 检出 {len(dets)} 个框 conf="
        f"{[round(float(d['conf']), 4) for d in dets]}")
    for d in dets:
        out(f"  物料编码框 conf={d['conf']:.3f} 原图坐标="
            f"{[round(float(v), 1) for v in d['orig_xyxy'].tolist()]}")
    os.makedirs(result_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(image_path))[0]
    result_path = os.path.join(result_dir, f"{base}_标注.jpg")
    vis = draw_boxes(img, dets)
    imwrite_unicode(result_path, vis)
    return img, r.rectified, dets, result_path


def recognize_image_file(image_path: str, result_dir: str,
                         log: LogFn = None,
                         ocr_backend: str = "plugin") -> dict:
    """对已有图片执行 检测 + OCR（上传图片识别用）。返回与 capture_scan 同构。"""
    def out(msg):
        if log:
            log(msg)

    try:
        img, rectified, dets, result_path = _detect_and_annotate(
            image_path, result_dir, log=log)
        out(f"标注图已保存: {os.path.basename(result_path)}")
        ocr_res = _ocr_with_plugin(rectified, dets, log=log,
                                   ocr_backend=ocr_backend)
        if ocr_res is not None and ocr_res.get("text"):
            engine = "RapidOCR" if ocr_backend == "rapid" else ("PaddleOCR" if ocr_backend == "paddle" else "插件OCR")
            out(f"编码识别: {ocr_res.get('text')!r}（{engine}）")
        return {"success": True, "photo_path": image_path,
                "result_path": result_path,
                "confs": [round(float(d["conf"]), 4) for d in dets],
                "times": {}, "error": None, "code": ocr_res}
    except Exception as e:
        out(f"识别异常: {e}")
        return {"success": False, "photo_path": image_path,
                "result_path": None, "confs": [], "times": {},
                "error": str(e), "code": None}