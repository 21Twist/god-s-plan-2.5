"""前置转正核心：外框检测 → 透视校正 → 180° 方向判别。

输入任意角度图纸，输出标准正向图 + 完整变换矩阵（原图→正向，含 180° 修正），
以及逆矩阵（正向→原图，供坐标逆映射）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple

import cv2
import numpy as np


@dataclass
class RectifyResult:
    rectified: np.ndarray          # 标准正向图（BGR）
    M: np.ndarray                  # 3x3 原图→正向图 透视/仿射矩阵（含方向修正）
    inv_M: np.ndarray              # 3x3 正向图→原图
    corners: Optional[np.ndarray]  # 检测到的外框 4 角（原图像素），失败为 None
    orient_k: int                  # 方向修正：顺时针 90° 旋转次数（0/1/2/3）
    success: bool                  # 外框检测是否成功

    @property
    def flipped180(self) -> bool:
        return self.orient_k == 2


def order_corners(pts: np.ndarray) -> np.ndarray:
    """把近矩形四角排成环 [p0,p1,p2,p3]，使 (p0,p1) 与 (p2,p3) 为长边对（对应图纸宽度）。

    - 极角排序得环（图像系逆时针），旋转环使最长边成为边 (0,1)。
    - 0/90/180/270 的方向歧义不在此处理，由 detect_orientation_k 统一修正；
      镜像（翻转）由透视变换的环方向一致性避免。
    """
    pts = np.asarray(pts, np.float32).reshape(4, 2)
    cx, cy = pts.mean(axis=0)
    ang = np.arctan2(pts[:, 1] - cy, pts[:, 0] - cx)
    ring = pts[np.argsort(ang)]  # 图像系逆时针环（从最左点起）
    e = np.linalg.norm(np.roll(ring, -1, axis=0) - ring, axis=1)  # 4 条边长
    if e[0] + e[2] < e[1] + e[3]:  # 让 (0,1),(2,3) 成为长边对
        ring = np.roll(ring, 1, axis=0)
    return ring


def _ring_is_clockwise(ring: np.ndarray) -> bool:
    s = 0.0
    for i in range(4):
        p0, p1 = ring[i], ring[(i + 1) % 4]
        s += p0[0] * p1[1] - p0[1] * p1[0]
    return s < 0  # 图像系（x 右 y 下）shoe-lace: 顺时针为负


def detect_outer_border(img: np.ndarray) -> Optional[np.ndarray]:
    """检测图纸外粗边框，返回原图上 4 角点（有序）或 None。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # 形态学闭合，弥合粗边框内部细缝
    kernel = np.ones((5, 5), np.uint8)
    bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    h, w = bw.shape[:2]
    # 图纸外框应覆盖画面较大比例（bbox ≥ 30% 画面面积）；
    # 直接取最大面积可能选中图纸内部的大结构（如大表格），故先按覆盖比例筛选。
    candidates = []
    for c in contours:
        x, y, cw, ch = cv2.boundingRect(c)
        if (cw * ch) / (w * h) >= 0.30:
            candidates.append((cv2.contourArea(c), c))
    c = max(candidates, key=lambda t: t[0])[1] if candidates else max(contours, key=cv2.contourArea)
    # 最小外接矩形四角（对轻微透视的图纸近似够准，且无方向歧义）
    rect = cv2.minAreaRect(c)
    ring = order_corners(cv2.boxPoints(rect))
    # 环方向一致性：检测源环方向，供 rectify 构造同向 dst 避免镜像
    return ring


def _corner_scores(img: np.ndarray):
    """4 个内角小块（占 25% 宽高）的结构分数 [左上, 右上, 右下, 左下]。

    分数 = 块内黑白交替次数（竖线 + 横线）。标题栏密集网格（横竖线交叉）
    产生的交替次数远高于稀疏的工程图形，是比黑密度更强的方向特征。
    """
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bw = (gray < 128).astype(np.uint8)
    h, w = bw.shape
    bw_, bh_ = max(12, int(w * 0.25)), max(12, int(h * 0.25))
    blocks = [bw[0:bh_, 0:bw_], bw[0:bh_, w - bw_:w], bw[h - bh_:h, w - bw_:w], bw[h - bh_:h, 0:bw_]]
    scores = []
    for b in blocks:
        s = float(np.abs(np.diff(b, axis=1)).sum() + np.abs(np.diff(b, axis=0)).sum())
        scores.append(s)
    return scores


def detect_orientation_k(rect1: np.ndarray) -> int:
    """判断转正图（方向存在 0/90/180/270 四向歧义）需顺时针旋转多少个 90° 才能让标题栏落在右下角。

    依据：标题栏（密集网格+文字）紧贴图纸右下角（国标惯例），其所在角块的结构分数最高。
    返回 k ∈ {0,1,2,3}（0=已正确）。
    """
    s = _corner_scores(rect1)
    best = int(np.argmax(s))
    return (2 - best) % 4  # 目标 br=2


def _orient_matrix(k: int, W: int, H: int) -> tuple:
    """返回 (R3x3, outW, outH)：在 W×H 坐标系上顺时针旋转 k*90° 的矩阵与输出尺寸。"""
    if k == 0:
        return np.eye(3, dtype=np.float64), W, H
    if k == 1:  # 顺时针 90°: (x,y) -> (H-1-y, x)
        R = np.array([[0.0, -1.0, H - 1.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
        return R, H, W
    if k == 2:  # 180°: (x,y) -> (W-1-x, H-1-y)
        R = np.array([[-1.0, 0.0, W - 1.0], [0.0, -1.0, H - 1.0], [0.0, 0.0, 1.0]])
        return R, W, H
    # k == 3: 逆时针 90°（= 顺时针 270°）: (x,y) -> (y, W-1-x)
    R = np.array([[0.0, 1.0, 0.0], [-1.0, 0.0, W - 1.0], [0.0, 0.0, 1.0]])
    return R, H, W


def rectify_image(img: np.ndarray, orient: bool = True) -> RectifyResult:
    """主入口：任意角度图纸 → 标准正向图。"""
    corners = detect_outer_border(img)
    if corners is None:
        # 检测失败：返回原样，M 为单位阵（逆映射无操作）
        h, w = img.shape[:2]
        M = np.eye(3, dtype=np.float64)
        return RectifyResult(img.copy(), M, M, None, 0, False)

    # 目标尺寸：环中 (0,1),(2,3) 为长边对 → 映射为水平（图纸宽度）
    p0, p1, p2, p3 = corners
    e01 = float(np.linalg.norm(p1 - p0))
    e23 = float(np.linalg.norm(p3 - p2))
    e12 = float(np.linalg.norm(p2 - p1))
    e30 = float(np.linalg.norm(p0 - p3))
    W = int(round(max(e01, e23)))
    H = int(round(max(e12, e30)))
    pad = 20  # 保留外框外侧少量白边
    W, H = W + 2 * pad, H + 2 * pad

    # dst 与源环同向，避免镜像；环起点/90°歧义由 detect_orientation_k 修正
    src = np.array([p0, p1, p2, p3], np.float32)
    if _ring_is_clockwise(src):
        dst = np.array([[pad, H - 1 - pad], [pad, pad], [W - 1 - pad, pad], [W - 1 - pad, H - 1 - pad]], np.float32)
    else:
        dst = np.array([[pad, pad], [W - 1 - pad, pad], [W - 1 - pad, H - 1 - pad], [pad, H - 1 - pad]], np.float32)
    M_persp = cv2.getPerspectiveTransform(src, dst)
    rect1 = cv2.warpPerspective(img, M_persp, (W, H), borderValue=(255, 255, 255), flags=cv2.INTER_LINEAR)

    k = detect_orientation_k(rect1) if orient else 0
    R, outW, outH = _orient_matrix(k, W, H)
    M_final = R @ M_persp  # 原图→正向图（含方向修正）
    rect2 = cv2.warpAffine(rect1, R[:2], (outW, outH), borderValue=(255, 255, 255), flags=cv2.INTER_LINEAR)

    inv_M = np.linalg.inv(M_final)
    return RectifyResult(rect2, M_final.astype(np.float64), inv_M.astype(np.float64), corners, k, True)


def apply_points_M(pts: np.ndarray, M: np.ndarray) -> np.ndarray:
    """把 Nx2 点集按 3x3 矩阵映射。"""
    ones = np.hstack([np.asarray(pts, np.float64), np.ones((len(pts), 1))])
    out = (M @ ones.T).T
    return out[:, :2] / out[:, 2:3]
