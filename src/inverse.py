"""坐标逆映射：正向图坐标 → 原图坐标。

透视/仿射变换下，正向图上的轴对齐矩形映射回原图是一个四边形；
这里给出四边形 4 点，以及其轴对齐外接矩形（输出用）。
"""
from __future__ import annotations

from typing import List

import numpy as np


def apply_matrix(pts: np.ndarray, M: np.ndarray) -> np.ndarray:
    """Nx2 点集按 3x3 矩阵（透视/仿射）映射。"""
    pts = np.asarray(pts, np.float64)
    ones = np.hstack([pts, np.ones((len(pts), 1))])
    out = (M @ ones.T).T
    return out[:, :2] / out[:, 2:3]


def map_box_to_original(xyxy: np.ndarray, inv_M: np.ndarray) -> dict:
    """把正向图轴对齐框映射回原图。

    Returns:
        dict: {poly: (4,2) 原图四边形, xyxy: (4,) 原图轴对齐外接矩形}
    """
    x1, y1, x2, y2 = xyxy
    corners = np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], np.float64)
    poly = apply_matrix(corners, inv_M)
    xyxy_o = np.array([poly[:, 0].min(), poly[:, 1].min(),
                       poly[:, 0].max(), poly[:, 1].max()], np.float64)
    return {"poly": poly, "xyxy": xyxy_o}


def map_detections(dets: List[dict], inv_M: np.ndarray) -> List[dict]:
    """批量映射，为每个检测附加原图坐标（原字典不变）。"""
    out = []
    for d in dets:
        m = map_box_to_original(d["xyxy"], inv_M)
        out.append({
            **d,
            "orig_poly": m["poly"],
            "orig_xyxy": m["xyxy"],
        })
    return out
