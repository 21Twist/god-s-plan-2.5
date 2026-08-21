# -*- coding: utf-8 -*-
"""PaddleOCR 本地识别后端（可替代 CZUR 插件 OCR）。

与 src/ocr.py 的分工：
- 本模块负责"识别裁剪图 → 返回原始文本串"
- 格式校验/候选纠正仍由 src/ocr.py 的 clean_code / clean_code_candidates 负责
"""
from __future__ import annotations

import os
import threading
import time

import cv2
import numpy as np

# 本地模型缓存根（避免使用被损坏的 ~/.paddlex）。若交付/运行目录存在
# paddlex_cache（由启动脚本或首次运行建立），优先指向它，彻底绕开坏缓存。
_LOCAL_CACHE = None
for _cand in (
    os.path.abspath(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                                 "weights", "paddlex_cache")),
):
    if os.path.isdir(_cand):
        _LOCAL_CACHE = _cand
        break

_ENGINE = None
_EXTRA = {}  # 记录实际使用的缓存路径 / 引擎类型（诊断用）
_LOCK = threading.Lock()
# 引擎状态：idle=未加载 loading=加载中 ready=就绪 error=加载失败(留原因)
_STATE = {"status": "idle", "msg": ""}
# 引擎就绪通知：预热/首次加载完成后唤醒等待者，避免忙等
_READY_EVENT = threading.Event()


def engine_state() -> dict:
    """返回引擎状态 dict（供启动预热/前端展示/诊断用）。"""
    with _LOCK:
        return {"status": _STATE["status"], "msg": _STATE["msg"]}


def wait_engine_ready(timeout: float = 12.0) -> bool:
    """等待引擎就绪。若正在加载（预热中）会阻塞等待；已就绪立即返回 True；
    超时或加载失败返回 False。供 OCR 前调用，避免对 6~7s 加载做重复尝试。"""
    if _ENGINE is not None:
        return True
    _READY_EVENT.wait(timeout)
    return _ENGINE is not None


def ocr_image_crop(crop: np.ndarray) -> str:
    """识别单块裁剪图（灰度或 BGR），返回识别出的原始文本串（可能多行拼接）。

    兼容 PaddleOCR 与 EasyOCR 两种引擎。失败返回空串。
    """
    if crop is None or crop.size == 0:
        return ""
    if crop.ndim == 2:
        crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
    elif crop.shape[2] == 4:
        crop = cv2.cvtColor(crop, cv2.COLOR_BGRA2BGR)
    eng = _get_engine()
    if eng is None:
        return ""
    backend = _EXTRA.get("backend")
    try:
        if backend == "easyocr":
            out = eng.readtext(crop, detail=1, paragraph=False, width_ths=0.7)
            return " ".join(str(r[1]).strip() for r in (out or []) if r and r[1])
        # PaddleOCR
        results = eng.predict(crop)
    except Exception:
        return ""
    texts = []
    for res in results or []:
        if isinstance(res, dict):
            texts.extend(res.get("rec_texts") or [])
        else:
            try:
                for line in res:
                    texts.append(line[1][0])
            except Exception:
                pass
    return " ".join(t.strip() for t in texts if t and t.strip())


def reset_engine() -> None:
    """（测试用）清空单例，强制下次重新加载。"""
    global _ENGINE
    with _LOCK:
        _ENGINE = None
        _STATE["status"] = "idle"
        _STATE["msg"] = ""
        _READY_EVENT.clear()


def _get_engine():
    """模块级单例：模型只加载一次。优先用本地 paddlex_cache（避免损坏的 ~/.paddlex）；
    若加载失败则回退到 EasyOCR（本机已装模型、离线可用）；两者都失败才报 error。
    """
    global _ENGINE
    with _LOCK:
        if _ENGINE is not None:
            return _ENGINE
        _STATE["status"] = "loading"
        _STATE["msg"] = ""
        try:
            # ---- 优先 PaddleOCR ----
            if _LOCAL_CACHE:
                os.environ.setdefault("PADDLE_PDX_CACHE_HOME", _LOCAL_CACHE)
            try:
                from paddleocr import PaddleOCR
                kwargs = dict(
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=False,
                    use_textline_orientation=False,
                )
                if _LOCAL_CACHE:
                    rec_dir = os.path.join(_LOCAL_CACHE, "official_models",
                                           "PP-OCRv6_medium_rec")
                    if os.path.isdir(rec_dir):
                        kwargs["text_recognition_model_dir"] = rec_dir
                        _EXTRA["rec_dir"] = rec_dir
                _ENGINE = PaddleOCR(**kwargs)
                _STATE["status"] = "ready"
                _STATE["msg"] = ""
                _EXTRA["backend"] = "paddle"
                return _ENGINE
            except Exception as e:
                _STATE["msg"] = f"paddle: {type(e).__name__}: {e}"
            # ---- 回退 EasyOCR ----
            try:
                import easyocr
                _ENGINE = easyocr.Reader(["en"], gpu=True, verbose=False)
                _STATE["status"] = "ready"
                _STATE["msg"] = ""
                _EXTRA["backend"] = "easyocr"
                return _ENGINE
            except Exception as e2:
                _STATE["msg"] += f" | easyocr: {type(e2).__name__}: {e2}"
            _STATE["status"] = "error"
            return None
        finally:
            _READY_EVENT.set()  # 无论成败都唤醒 wait_engine_ready 的等待者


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