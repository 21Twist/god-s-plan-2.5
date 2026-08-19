"""可视化：原图画物料编码框 + 置信度。"""
from __future__ import annotations

from typing import List

import cv2
import numpy as np


def draw_boxes(img: np.ndarray, dets: List[dict],
               color=(0, 0, 255), thickness: int = 3,
               show_conf: bool = True, use_poly: bool = True) -> np.ndarray:
    """在 img（BGR）上画框。检测需含 orig_xyxy / orig_poly（原图坐标）。"""
    out = img.copy()
    for d in dets:
        if use_poly and "orig_poly" in d:
            pts = np.round(d["orig_poly"]).astype(int)
            cv2.polylines(out, [pts], True, color, thickness)
        else:
            xyxy = np.round(d.get("orig_xyxy", d.get("xyxy"))).astype(int)
            cv2.rectangle(out, tuple(xyxy[:2]), tuple(xyxy[2:]), color, thickness)
        if show_conf:
            label = f"{d['cls_name']} {d['conf']:.2f}"
            x, y = np.round(d.get("orig_xyxy", d.get("xyxy"))[:2]).astype(int)
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.7, 2)
            cv2.rectangle(out, (x, y - th - 8), (x + tw, y), color, -1)
            cv2.putText(out, label, (x, y - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                        (255, 255, 255), 2, cv2.LINE_AA)
    return out
