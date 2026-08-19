"""后处理规则过滤：对 YOLO 原始检测做规则约束。

模板先验（公司固定模板，标题栏在右下角）：
  - 物料编码单元格尺寸占比、宽高比落在合理区间
  - 候选框中心应在图纸右下 2/3 区域内（标题栏内）
"""
from __future__ import annotations

from typing import List

import numpy as np


def filter_detections(dets: List[dict], img_h: int, img_w: int,
                      conf_thr: float = 0.25,
                      min_w_ratio: float = 0.02, min_h_ratio: float = 0.015,
                      max_w_ratio: float = 0.25, max_h_ratio: float = 0.12,
                      ar_range=(0.3, 8.0),
                      region: str = "bottom_right") -> List[dict]:
    """规则过滤，返回保留的检测（按置信度降序）。"""
    kept = []
    for d in dets:
        x1, y1, x2, y2 = d["xyxy"]
        w = x2 - x1
        h = y2 - y1
        if d["conf"] < conf_thr:
            continue
        if not (min_w_ratio * img_w <= w <= max_w_ratio * img_w):
            continue
        if not (min_h_ratio * img_h <= h <= max_h_ratio * img_h):
            continue
        ar = w / max(h, 1e-6)
        if not (ar_range[0] <= ar <= ar_range[1]):
            continue
        if region == "bottom_right":
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            if not (cx > img_w * 0.4 and cy > img_h * 0.5):
                continue
        kept.append(d)
    kept.sort(key=lambda d: d["conf"], reverse=True)
    return kept
