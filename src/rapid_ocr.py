# -*- coding: utf-8 -*-
"""RapidOCR (onnxruntime) 本地识别后端 —— 可选替代 PaddleOCR。

与 src/paddle_ocr.py 同构：模块级单例 + 就绪事件，识别裁剪图 → 原始文本串。
优势（针对本机实测）：
- CPU 上 onnxruntime 通常比 CPU 版 PaddleOCR 快（识别裁剪区预期 1.5~3×）；
- 模型随 pip 包自带（或首次使用时落 ~/.rapidocr），完全不依赖 weights/paddlex_cache
  ——天然绕开损坏/无权限的 Paddle 模型缓存（inference.yml ACL 隐患，2026-08-24 实测）。

接口与 paddle_ocr 对齐：_get_engine() / wait_engine_ready() / engine_state() /
ocr_image_crop() / reset_engine()。识别结果格式与 src/ocr.py::clean_code 解耦。
"""
from __future__ import annotations

import threading

import cv2
import numpy as np

_ENGINE = None
_EXTRA = {"backend": "rapid"}  # 记录实际引擎/设备（诊断/前端展示用）
_LOCK = threading.Lock()
# 引擎状态：idle=未加载 loading=加载中 ready=就绪 error=加载失败(留原因)
_STATE = {"status": "idle", "msg": ""}
_READY_EVENT = threading.Event()
# 计算设备选择（v1.4.5）："auto"=CUDA 优先失败回落 CPU（默认）；
# "gpu"=优先 CUDA（机器无 CUDA 库仍回落 CPU 并如实记录）；
# "cpu"=纯 CPU，完全不尝试 CUDA（适合无独显/核显电脑）。
_DEVICE = "auto"


def set_device(device: str) -> None:
    """设置 RapidOCR 计算设备（"auto"/"gpu"/"cpu"），引擎下次构建/重置后生效。"""
    global _DEVICE
    _DEVICE = device if device in ("auto", "gpu", "cpu") else "auto"


def _detect_device_runtime(eng) -> str:
    """按 rec 会话实际执行提供方返回 "gpu"/"cpu"。"""
    try:
        sess = eng.text_recognizer.session
        provs = sess.session.get_providers() if hasattr(sess, "session") else []
        if "CUDAExecutionProvider" in provs:
            return "gpu"
        if provs:
            return "cpu"
    except Exception:
        pass
    return ""


def engine_state() -> dict:
    """返回引擎状态 dict（供启动预热/前端展示/诊断用）。"""
    with _LOCK:
        return {"status": _STATE["status"], "msg": _STATE["msg"]}


def wait_engine_ready(timeout: float = 20.0) -> bool:
    """等待引擎就绪；正在加载中会阻塞等待；已就绪立即返回 True；超时/失败返回 False。"""
    if _ENGINE is not None:
        return True
    _READY_EVENT.wait(timeout)
    return _ENGINE is not None


def _ensure_cuda_dll_path() -> None:
    """onnxruntime-gpu 需要 CUDA/cuDNN 运行库；torch 自带全套（CUDA 12.x + cuDNN 9），
    把 torch\\lib 加进 DLL 搜索路径即可（机器实测 CUDAExecutionProvider 可创建）。"""
    try:
        import torch
        import os
        os.add_dll_directory(os.path.join(os.path.dirname(torch.__file__), "lib"))
    except Exception:
        pass


def _patch_rapid_cuda(_rutils) -> None:
    """绕过 rapidocr 1.2.x 的 update_cls/rec_params 前缀 bug（只剥 model_path 前缀，
    rec_use_cuda=True 会写进无效键）：在其参数更新逻辑外包一层，凡显式要求 CUDA
    就把 Det/Cls/Rec 三段的 use_cuda 全部置 True（2026-08-24 实锤：仅 Det 生效）。
    无 CUDA 库时 OrtInferSession 自动回落 CPU（有告警），不影响使用。"""
    if getattr(_rutils.UpdateParameters, "_ftw_patched", False):
        return
    _orig_call = _rutils.UpdateParameters.__call__

    def _patched_call(self, config, **kwargs):
        cfg = _orig_call(self, config, **kwargs)
        if kwargs.get("use_cuda"):
            for sec in ("Det", "Cls", "Rec"):
                cfg[sec]["use_cuda"] = True
        return cfg

    _rutils.UpdateParameters.__call__ = _patched_call
    _rutils.UpdateParameters._ftw_patched = True


def _get_engine():
    """模块级单例：模型只加载一次。返回 RapidOCR 实例；失败返回 None 并记录原因。"""
    global _ENGINE
    with _LOCK:
        if _ENGINE is not None:
            return _ENGINE
        _STATE["status"] = "loading"
        _STATE["msg"] = ""
        try:
            device = _DEVICE  # "auto"/"gpu"/"cpu"（set_device 设置，默认 auto）
            if device != "cpu":
                _ensure_cuda_dll_path()
            from rapidocr_onnxruntime import RapidOCR
            import rapidocr_onnxruntime.utils as _rutils
            # rapidocr 1.2.x 的 update_cls/rec_params 只剥 model_path 前缀，
            # 传 rec_use_cuda=True 会原样写入无效键 use_cuda 仍为 False（2026-08-24 实锤，
            # 排查见探测：Det=True 而 Cls/Rec=False）。这里统一在其参数更新后强制三段 use_cuda。
            # 仅当显式要求 CUDA 时才强制；无 CUDA 库时 OrtInferSession 自动回落 CPU（有告警）。
            # 关键调参（2026-08-24 实测 9 页理光件定稿）：det_limit_side_len=320（min 模式）。
            # rapidocr det 默认把输入短边放大到 736（116x423 的编码框 → ~2946x736 大图，
            # CPU ~1.5s/页）；320 只放大 ~2.8×，CPU ~0.87s/页且 7/9 精确命中 0 错码。
            # det_limit_type='max' 虽更快（~0.45s/页）但原尺寸 det 分框重叠会让个别页
            # 读多字符（p6 读成 MH21IC 错码），勿用。
            # det_model_path=None：rapidocr update_det_params 要求显式提供该键
            #（否则 KeyError），传 None 回落包内默认模型。
            # use_cuda：本机已装 onnxruntime-gpu（Py3.13 有 wheel，paddle GPU 没有），
            # RTX4060 下 OCR 每页 ~几十 ms。注意必须同时传 det/cls/rec 各自的 use_cuda
            #（rapidocr 的 Det/Cls/Rec 模块段各自默认 false，只传全局 use_cuda 不生效，
            # 2026-08-24 实测 rec 会话仍是 CPUExecutionProvider）。
            # 若无 CUDA 库/会话建失败则自动回退 CPU。
            gpu_kw = dict(use_cuda=True, det_use_cuda=True, cls_use_cuda=True,
                          rec_use_cuda=True,
                          det_model_path=None, cls_model_path=None, rec_model_path=None,
                          det_limit_side_len=320)
            cpu_kw = dict(det_model_path=None, det_limit_side_len=320)
            if device == "cpu":
                # 明确选 CPU：不碰 CUDA（不装 DLL、不打补丁、不建 CUDA 会话）
                _try_kwargs = (cpu_kw, {})
            else:
                # "auto"（默认）与 "gpu" 都走 CUDA 优先；"gpu" 在无 CUDA 库时
                # 同样回落 CPU（会如实记录到 _EXTRA["device"]），不影响使用
                _try_kwargs = (gpu_kw, cpu_kw, {})
            _ENGINE = None
            _last_err = None
            for kw in _try_kwargs:
                try:
                    if kw.get("use_cuda"):
                        _patch_rapid_cuda(_rutils)
                    _ENGINE = RapidOCR(**kw)
                    break
                except TypeError:
                    if not kw:
                        raise
                except Exception as e:  # CUDA 会话/模型加载失败 → 下一档
                    _last_err = e
            if _ENGINE is None:
                raise RuntimeError(f"RapidOCR 引擎构建失败: {_last_err}")
            # 实际设备以 rec 会话提供方为准（CUDA 库缺失时 GPU 档会自动回落 CPU）
            _EXTRA["device"] = _detect_device_runtime(_ENGINE) or "cpu"
            _STATE["status"] = "ready"
        except Exception as e:
            _STATE["status"] = "error"
            _STATE["msg"] = f"{type(e).__name__}: {e}"
        finally:
            _READY_EVENT.set()
        return _ENGINE


def ocr_image_crop(crop: np.ndarray) -> str:
    """识别单块裁剪图（灰度或 BGR），返回原始文本串（可能多行拼接）。失败返回空串。"""
    if crop is None or crop.size == 0:
        return ""
    if crop.ndim == 2:
        crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
    elif crop.shape[2] == 4:
        crop = cv2.cvtColor(crop, cv2.COLOR_BGRA2BGR)
    eng = _get_engine()
    if eng is None:
        return ""
    try:
        out = eng(crop)
        # rapidocr 返回 (result, elapse)；防御性兼容只返回 result 的版本
        result = out[0] if isinstance(out, tuple) else out
    except Exception:
        return ""
    texts = []
    for item in result or []:
        try:
            if isinstance(item, dict):
                t = item.get("text") or item.get("rec_texts") or ""
                texts.append(str(t) if isinstance(t, str) else " ".join(t))
            else:
                texts.append(str(item[1]))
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