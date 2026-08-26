"""YOLO 推理封装：正向图 → 物料编码框（xyxy 像素坐标 + 置信度）。"""
from __future__ import annotations

from typing import List, Optional

import numpy as np
import torch
from ultralytics import YOLO

# 类别 id → 名称（与 data.yaml 一致）
CLASS_NAMES = {0: "material_code"}

# 默认设备：有 NVIDIA 独显用 CUDA("0")；纯 CPU 机器自动用 cpu（硬编码 "0" 会让无独显机 CUDA 报错）
_DEFAULT_DEVICE = "0" if torch.cuda.is_available() else "cpu"


class MaterialCodeDetector:
    """轻量封装，延迟加载模型，避免重复构造。"""

    def __init__(self, weights: str = "runs/matcode/weights/best.pt",
                 conf: float = 0.25, iou: float = 0.5, imgsz: int = 640,
                 device: str = _DEFAULT_DEVICE):
        self.conf = conf
        self.iou = iou
        self.imgsz = imgsz
        self.model = YOLO(weights)
        self.device = device

    def predict(self, img: np.ndarray) -> List[dict]:
        """返回检测列表：[{cls, cls_name, conf, xyxy: np.array([x1,y1,x2,y2])}]。

        xyxy 为 img 像素坐标系（正向图）。"""
        results = self.model.predict(
            img, conf=self.conf, iou=self.iou, imgsz=self.imgsz,
            device=self.device, verbose=False,
        )[0]
        out = []
        if results.boxes is None:
            return out
        boxes = results.boxes
        xyxy = boxes.xyxy.cpu().numpy()
        confs = boxes.conf.cpu().numpy()
        clss = boxes.cls.cpu().numpy().astype(int)
        for xy, c, cl in zip(xyxy, confs, clss):
            out.append({
                "cls": int(cl),
                "cls_name": CLASS_NAMES.get(int(cl), str(int(cl))),
                "conf": float(c),
                "xyxy": np.asarray(xy, np.float64),
            })
        return out
