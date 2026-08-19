"""前置转正自测：对 data/rotated 批量转正并统计指标。

指标:
  flip_ok  : 转正图标题栏密度应落在右下象限（180° 判别 + 转正方向正确率）
  map_ok   : 真值物料框经 M 映射到正向图后应落在右下 1/3 区域（变换一致性）
  corner_rect: 转正后外框四边形接近矩形的比例（透视/旋转残留）
"""
from __future__ import annotations

import argparse
import json
import os

import cv2
import numpy as np

from .rectify import RectifyResult, apply_points_M, rectify_image


def run(args) -> None:
    anno_path = os.path.join(args.data, "annotations.json")
    with open(anno_path, encoding="utf-8") as f:
        annos = json.load(f)

    n_flip_ok = n_map_ok = n_corner = 0
    bad = []
    os.makedirs(args.out, exist_ok=True)
    for a in annos:
        img = cv2.imread(os.path.join(args.data, a["image"]))
        r: RectifyResult = rectify_image(img)
        H, W = r.rectified.shape[:2]
        # 1) 方向判别后标题栏应在右下角块（结构分数）
        from .rectify import _corner_scores
        d = _corner_scores(r.rectified)
        flip_ok = d[2] >= max(d) - 1e-6  # br 最大
        # 2) 真值框映射回正向图，应位于右下 1/3 区域
        fwd = apply_points_M(np.array(a["mat_poly"], np.float32), r.M)
        fx1, fy1 = fwd.min(axis=0)
        fx2, fy2 = fwd.max(axis=0)
        map_ok = (fx1 > W * 0.5) and (fy1 > H * 0.4) and (fx1 < fx2 <= W) and (fy1 < fy2 <= H)
        # 3) 外框角点接近矩形（角 ≈ 90°）
        if r.corners is not None:
            c = apply_points_M(r.corners, r.M)
            ok = True
            for i in range(4):
                p0, p1, p2 = c[i], c[(i + 1) % 4], c[(i + 2) % 4]
                v1, v2 = p0 - p1, p2 - p1
                cos_a = float(np.dot(v1, v2) / (np.linalg.norm(v1) * np.linalg.norm(v2) + 1e-9))
                if abs(cos_a) > 0.06:  # 角度偏离 90° 超过 ~3.4°
                    ok = False
                    break
            if ok:
                n_corner += 1
        if flip_ok:
            n_flip_ok += 1
        if map_ok:
            n_map_ok += 1
        else:
            bad.append((a["image"], r.orient_k, round(fx1 / W, 2), round(fy1 / H, 2)))
        # 可视化转正结果
        vis = r.rectified.copy()
        cv2.rectangle(vis, (int(fx1), int(fy1)), (int(fx2), int(fy2)), (0, 0, 255), 3)
        cv2.imwrite(os.path.join(args.out, os.path.splitext(a["image"])[0] + "_rect.jpg"), vis)

    n = len(annos)
    print(f"共 {n} 张")
    print(f"方向判别正确(标题栏在右下): {n_flip_ok}/{n} = {n_flip_ok / n:.1%}")
    print(f"真值框映射落位正确: {n_map_ok}/{n} = {n_map_ok / n:.1%}")
    print(f"转正后外框近矩形: {n_corner}/{n} = {n_corner / n:.1%}")
    if bad:
        print("落位失败样例:", bad[:10])


def main() -> None:
    ap = argparse.ArgumentParser(description="前置转正自测")
    ap.add_argument("--data", default="data/rotated")
    ap.add_argument("--out", default="output/rectify")
    run(ap.parse_args())


if __name__ == "__main__":
    main()
