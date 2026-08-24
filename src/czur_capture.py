"""CZUR 拍照 + 检测 + 编码 OCR 核心（可复用：脚本 / 网页后端）。

流程：连4服务器 → 初始化 → 打开摄像头 → 灰度拍照(递增命名)
      → 检测物料编码框 → 插件 OCR 识别编码 → 保存标注图 → 返回结果。
"""
from __future__ import annotations

import glob
import os
import re
import sys
import time
from typing import Callable, Optional

import numpy as np
import cv2

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEIGHTS = os.path.join(PROJECT_DIR, "weights", "matcode_real3_best.pt")
LICENSE_FILE = os.path.join(PROJECT_DIR, "czur_license.txt")

sys.path.insert(0, PROJECT_DIR)
from src.czur_client import CZURClient                       # noqa: E402
from src.orientation.rectify import rectify_image            # noqa: E402
from src.yolo_utils.inference import MaterialCodeDetector    # noqa: E402
from src.postprocess import filter_detections                # noqa: E402
from src.inverse import map_detections                       # noqa: E402
from src.visualize import draw_boxes                         # noqa: E402

LogFn = Optional[Callable[[str], None]]

# 编码区域模板位置（转正图归一化，检测失败时的兜底）
MAT_REL = (0.8431, 0.8826, 0.9718, 0.9240)


def imread_unicode(path: str):
    data = np.fromfile(path, dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def imwrite_unicode(path: str, img) -> bool:
    ok, buf = cv2.imencode(".jpg", img)
    if ok:
        buf.tofile(path)
    return ok


def next_filename(input_dir: str) -> str:
    """找 input 目录里最大的纯数字编号（如 1.jpg），返回下一个（不重复）。"""
    nums = []
    for f in glob.glob(os.path.join(input_dir, "*.jpg")):
        m = re.fullmatch(r"(\d+)\.jpg", os.path.basename(f))
        if m:
            nums.append(int(m.group(1)))
    n = (max(nums) + 1) if nums else 1
    return os.path.join(input_dir, f"{n}.jpg")


def capture_and_detect(input_dir: str, result_dir: str,
                       log: LogFn = None, do_ocr: bool = True,
                       ocr_backend: str = "plugin") -> dict:
    """拍照一张 → 检测 → OCR。log(line) 可选回调。

    ocr_backend: "plugin"=CZUR 插件 OCR（默认）；"paddle"=本地 PaddleOCR。
    """
    def out(msg: str) -> None:
        if log:
            log(msg)
        else:
            print(msg)

    os.makedirs(result_dir, exist_ok=True)
    photo_path = next_filename(input_dir)
    license_key = open(LICENSE_FILE, encoding="utf-8").read().strip()
    times = {}
    ocr_res = None
    dets = []
    c = CZURClient(timeout=15)
    try:
        # ---------- 拍照 ----------
        t0 = time.perf_counter()
        c.connect_all()
        r = c.initialize(license_key)
        if r.get("error") != 0:
            out(f"初始化失败 error={r.get('error')}（检查 czur_license.txt 与插件服务）")
            return {"success": False, "photo_path": None, "result_path": None,
                    "confs": [], "times": {}, "error": "初始化失败", "code": None}
        out("初始化成功")
        r = c.open_device(index=0)
        if r.get("error") != 0:
            code = r.get("error")
            out(f"打开摄像头失败 error={code}（可能被 Demo/CZURScanner 占用）")
            # error=13 表示未检测到扫描仪设备（插件日志: no devices were detected）
            msg = ("未检测到扫描仪设备：请检查扫描仪 USB 连接与电源"
                   if code == 13 else
                   f"打开摄像头失败(error={code})：设备被占用或未就绪，请关闭 CZURScanner / Demo 页面")
            return {"success": False, "photo_path": None, "result_path": None,
                    "confs": [], "times": {}, "error": msg, "code": None}
        times["conn"] = time.perf_counter() - t0
        out(f"摄像头已打开（连接耗时 {times['conn']:.2f} s）")
        # 拍照：递增间隔重试（error=50 图像未就绪），低频探测避免干扰设备处理。
        # 上限收短：总等待 ≤ 7s，且每次失败都提示进度，避免长时间静默卡死
        payload = {"id": 13, "index": 0, "file": photo_path, "dpi": 0,
                   "color": 2, "round": 0, "adjust": 0, "bcr": 0,
                   "bpd": 0, "quality": 75, "compress": 1}
        r = None
        for attempt, w in enumerate((0.5, 0.5, 1.0, 2.0, 3.0), 1):
            r = c._send(payload)
            if r.get("error") != 50:
                break
            out(f"图像未就绪，自动重试中 ({attempt}/5)…")
            time.sleep(w)
        if r.get("error") != 0:
            out(f"拍照失败 error={r.get('error')}")
            return {"success": False, "photo_path": None, "result_path": None,
                    "confs": [], "times": times, "error": "拍照失败（设备响应异常，请检查扫描仪连接）", "code": None}
        # 等待照片文件落盘（0.25s 步进，上限 6s，避免静默久等）
        for _ in range(24):
            if os.path.exists(photo_path) and os.path.getsize(photo_path) > 0:
                break
            time.sleep(0.25)
        times["photo"] = time.perf_counter() - t0
        if not os.path.exists(photo_path):
            out("拍照未生成文件")
            return {"success": False, "photo_path": None, "result_path": None,
                    "confs": [], "times": times, "error": "文件未生成", "code": None}
        out(f"拍照完成: {os.path.basename(photo_path)} "
            f"({os.path.getsize(photo_path) // 1024} KB) | 耗时 {times['photo']:.2f} s")

        # ---------- 检测 ----------
        t1 = time.perf_counter()
        img = imread_unicode(photo_path)
        r = rectify_image(img)
        hh, ww = r.rectified.shape[:2]
        out(f"转正: ok={r.success} k={r.orient_k} {ww}x{hh}")
        if not r.success or min(ww, hh) < 200 or max(ww, hh) / max(min(ww, hh), 1) > 25:
            out("警告: 画面中未检测到完整图纸外框（图纸可能未放好/不在视野），检出结果可能为空")
        det = MaterialCodeDetector(WEIGHTS)
        raw = det.predict(r.rectified)
        dets = filter_detections(raw, *r.rectified.shape[:2])
        dets = map_detections(dets, r.inv_M)
        res_name = os.path.splitext(os.path.basename(photo_path))[0] + "_标注.jpg"
        result_path = os.path.join(result_dir, res_name)
        vis = draw_boxes(img, dets)
        imwrite_unicode(result_path, vis)
        times["detect"] = time.perf_counter() - t1
        confs = [round(float(d["conf"]), 4) for d in dets]
        out(f"检测完成: 检出 {len(dets)} 个框 conf={confs} | 耗时 {times['detect']:.2f} s")
        for d in dets:
            out(f"  物料编码框 conf={d['conf']:.3f} 原图坐标="
                f"{[round(float(v), 1) for v in d['orig_xyxy'].tolist()]}")
        out(f"标注图已保存: {os.path.basename(result_path)}")

        # ---------- 编码 OCR ----------
        if do_ocr:
            t2 = time.perf_counter()
            try:
                from src.ocr import ocr_material_code, paddle_material_code, rapid_material_code
                if ocr_backend in ("paddle", "rapid"):
                    from src.paddle_ocr import engine_state as pd_state
                    from src.rapid_ocr import engine_state as rp_state
                    st = pd_state() if ocr_backend == "paddle" else rp_state()
                    if st["status"] == "loading":
                        out(f"{'PaddleOCR' if ocr_backend == 'paddle' else 'RapidOCR'} 引擎预热中，等待加载完成…")
                    elif st["status"] == "error":
                        out(f"⚠ {'PaddleOCR' if ocr_backend == 'paddle' else 'RapidOCR'} 引擎上次加载失败: "
                            f"{st['msg']}（本次自动重试）")
                if dets:
                    xyxy = np.asarray(dets[0]["xyxy"], np.float64)
                else:
                    xyxy = np.array([MAT_REL[0] * ww, MAT_REL[1] * hh,
                                     MAT_REL[2] * ww, MAT_REL[3] * hh])
                if ocr_backend == "paddle":
                    # 本地 PaddleOCR：不依赖插件连接，纯本地推理
                    ocr_res = paddle_material_code(r.rectified, xyxy)
                    if ocr_res.get("text"):
                        out(f"编码识别 (PaddleOCR): {ocr_res['text']!r}")
                    else:
                        out(f"编码识别 (PaddleOCR): 未识别到有效编码 (raw={ocr_res['raw']!r})")
                elif ocr_backend == "rapid":
                    # 本地 RapidOCR(onnxruntime)：不依赖插件连接/Paddle 模型缓存，纯本地推理
                    ocr_res = rapid_material_code(r.rectified, xyxy)
                    if ocr_res.get("text"):
                        out(f"编码识别 (RapidOCR): {ocr_res['text']!r}")
                    else:
                        out(f"编码识别 (RapidOCR): 未识别到有效编码 (raw={ocr_res['raw']!r})")
                else:
                    ocr_res = ocr_material_code(r.rectified, xyxy, c)
                    out(f"编码识别: {ocr_res['text']!r}（插件OCR）")
            except Exception as e:
                out(f"编码识别失败: {e}")
            times["ocr"] = time.perf_counter() - t2
            if times["ocr"] >= 2.0:
                out(f"识别耗时 {times['ocr']:.1f} s（含引擎首次加载或设备等待）")
    finally:
        c.close()

    return {"success": True, "photo_path": photo_path, "result_path": result_path,
            "confs": confs, "times": times, "error": None, "code": ocr_res}
