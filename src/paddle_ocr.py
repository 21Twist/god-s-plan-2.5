# -*- coding: utf-8 -*-
"""PaddleOCR 本地识别后端（可替代 CZUR 插件 OCR）。

与 src/ocr.py 的分工：
- 本模块负责"识别裁剪图 → 返回原始文本串"
- 格式校验/候选纠正仍由 src/ocr.py 的 clean_code / clean_code_candidates 负责
"""
from __future__ import annotations

import threading

import cv2
import numpy as np

_ENGINE = None
_LOCK = threading.Lock()


def _get_engine():
    """模块级单例：模型只加载一次（约 1~3 秒）。"""
    global _ENGINE
    if _ENGINE is None:
        with _LOCK:
            if _ENGINE is None:
                from paddleocr import PaddleOCR
                # 本地已缓存 PP-OCRv6_medium_det / PP-OCRv6_medium_rec
                _ENGINE = PaddleOCR(
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=False,
                    use_textline_orientation=False,
                )
    return _ENGINE


def ocr_image_crop(crop: np.ndarray) -> str:
    """识别单块裁剪图（灰度或 BGR），返回识别出的原始文本串（可能多行拼接）。

    失败（模型/推理异常）时返回空串并由调用方决定回退策略。
    """
    if crop is None or crop.size == 0:
        return ""
    if crop.ndim == 2:
        crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
    elif crop.shape[2] == 4:
        crop = cv2.cvtColor(crop, cv2.COLOR_BGRA2BGR)
    try:
        results = _get_engine().predict(crop)
    except Exception:
        return ""
    texts = []
    for res in results or []:
        if isinstance(res, dict):
            # PaddleOCR 3.x：{"rec_texts": [...], "rec_scores": [...], ...}
            texts.extend(res.get("rec_texts") or [])
        else:
            # PaddleOCR 2.x 兼容：[ [ [box], (text, conf) ], ... ]
            try:
                for line in res:
                    texts.append(line[1][0])
            except Exception:
                pass
    return " ".join(t.strip() for t in texts if t and t.strip())


def test_crop_roundtrip(text: str) -> str:
    """自测：把 text 画成图再识别，返回识别结果（验证引擎可用）。"""
    img = np.full((120, 640, 3), 255, np.uint8)
    cv2.putText(img, text, (10, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.6,
                (0, 0, 0), 3, cv2.LINE_AA)
    return ocr_image_crop(img)


if __name__ == "__main__":
    import os
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from src.ocr import clean_code
    for t in ["T.MH2IC.01.05.004A", "M.DSNBQ.01.03.017A", "T.9I4QT.01.05.002B"]:
        got = test_crop_roundtrip(t)
        print(f"画 {t!r} -> 识别 {got!r} -> clean {clean_code(got)!r}")