"""物料编码 OCR：复用 CZUR 插件自带 OCR（CZUR_ID_OCR_TextEx）。

优势：零额外依赖、比 EasyOCR 更准（印刷体字母数字识别稳定）。
用法：需在 CZURClient 连接 + initialize + open_device 后调用。
"""
from __future__ import annotations

import os
import re

import cv2
import numpy as np

# 合法字符（fallback 用）：字母数字 + 点/连字符
_VALID = re.compile(r"[^A-Z0-9.\-/_]")

# ---- 编码格式（硬性约束，用户规定）：A.AAAAA.NN.NN.NNNA ----
# 第1部分: 1位大写字母 | 第2部分: 5位【字母或数字】混合（如 9I4QT）
# 第3/4部分: 2位数字 | 第5部分: 3位数字 + 1位大写字母
# 严格校验：输出必须完全匹配，否则视为识别失败
_STRICT = re.compile(r"^[A-Z]\.[A-Z0-9]{5}\.[0-9]{2}\.[0-9]{2}\.[0-9]{3}[A-Z]$")
# 数字位修正：混淆字母 → 数字
_DIGIT_FIX = str.maketrans({
    "I": "1", "L": "1", "l": "1", "O": "0", "o": "0",
    "S": "5", "B": "8", "G": "6", "Z": "2", "Q": "0",
})
# 字母位修正：混淆数字 → 字母
_LETTER_FIX = str.maketrans({
    "0": "O", "1": "I", "5": "S", "8": "B", "6": "G", "2": "Z", "4": "A",
})

# 第二段歧义字符（OCR 常见混淆，用于生成候选编码）：1↔I、l→I、0↔O、2↔Z、I↔T
# （2↔Z 为 2026-08-24 新增：理光扫描件实测 rec 把图上 '2' 稳定读成 'Z'
#  如 T.MH2IC→T.MHZIC；由候选 + BOM 已知编码裁决，绝不强改真含 Z 的编码）
# （I↔T 为同日补录：p7 实测 rec 把 'T.MH2IC.01.05.013A' 读成 'T.MHZTC...'，
#   '2'→'Z' 与 'I'→'T' 同时发生，候选路径即可恢复真值；同样只生成候选，不改 base）
_SECOND_AMBIG = {"1": "I", "I": "1", "l": "I", "0": "O", "O": "0",
                 "2": "Z", "Z": "2", "I": "T", "T": "I"}


def crop_region(rectified: np.ndarray, xyxy: np.ndarray, scale: int = 2) -> np.ndarray:
    """按 xyxy 裁剪编码区域并放大（返回灰度放大图）。"""
    x1, y1, x2, y2 = [int(round(v)) for v in xyxy]
    h, w = rectified.shape[:2]
    x1, y1 = max(0, x1 - 6), max(0, y1 - 6)
    x2, y2 = min(w, x2 + 6), min(h, y2 + 6)
    crop = rectified[y1:y2, x1:x2]
    if scale != 1:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    return crop


def paddle_crop_scale(crop_hw) -> int:
    """OCR 裁剪放大倍率（paddle/rapid 共用）：框已经够大就不再 2 倍放大。

    实测（CPU 版 Paddle）：PDF 扫描编码框约 280x70、高拍仪约 620x140，
    scale=1 与 scale=2 准确率相同，2 倍放大只让 OCR 从 ~1.3s 拖到 ~1.9s/页。
    仅小框（高拍仪远景/检测框偏小）才放大。
    """
    h, w = int(crop_hw[0]), int(crop_hw[1])
    if min(h, w) >= 56 and max(h, w) >= 220:
        return 1
    return 2


def _prepare_crop(rectified: np.ndarray, xyxy: np.ndarray) -> np.ndarray:
    """按检测框裁剪并套用自适应倍率（v1.4.1：大框不再 2 倍放大）。paddle/rapid 共用。"""
    crop = crop_region(rectified, xyxy, scale=1)
    scale = paddle_crop_scale(crop.shape[:2])
    if scale != 1:
        crop = cv2.resize(crop, None, fx=scale, fy=scale,
                          interpolation=cv2.INTER_CUBIC)
    return crop


def clean_code(text: str) -> str:
    """严格按格式 A.AAAAA.NN.NN.NNNA 提取并强制修正 OCR 结果。

    策略：去中文/空白后取字母数字核心串，滑动 14 字符窗口，
    按位置归类为 5 段（1字母/5字母/2数字/2数字/3数字+1字母），
    每段做混淆修正，最终必须通过严格正则校验；不通过返回空（宁缺毋滥）。
    2026-08-24 修复对齐：不再返回"第一个通过校验的窗口"，而是取
    "修正代价最小"的窗口（同分取更早）——修掉首过窗口差一位错排问题
    （如 raw='554eny : T. LEEDS. 02. 01. 0414' 旧版错出
     'Y.TLEED.50.20.104I'，正确窗口 'T.LEEDS.02.01.041A' 代价更小）。
    """
    if not text:
        return ""
    core = re.sub(r"[^A-Za-z0-9]", "", text).upper()
    if len(core) < 14:
        return ""
    best, best_fixes = "", None
    for start in range(len(core) - 13):
        win = core[start:start + 14]
        p1 = win[0].translate(_LETTER_FIX)
        # 第2段：字母/数字混合（如 9I4QT），原样保留，不做强制字母修正
        p2 = win[1:6]
        p3 = win[6:8].translate(_DIGIT_FIX)
        p4 = win[8:10].translate(_DIGIT_FIX)
        p5 = win[10:13].translate(_DIGIT_FIX) + win[13].translate(_LETTER_FIX)
        cand = f"{p1}.{p2}.{p3}.{p4}.{p5}"
        if not _STRICT.match(cand):
            continue
        # 对齐评分：统计该窗口实际发生替换的字符数，替换越少越可信
        fixes = ((win[0] != p1)
                 + sum(a != b for a, b in zip(win[6:8], p3))
                 + sum(a != b for a, b in zip(win[8:10], p4))
                 + sum(a != b for a, b in zip(win[10:13], p5[:3]))
                 + (win[13] != p5[-1]))
        if best_fixes is None or fixes < best_fixes:
            best, best_fixes = cand, fixes
    return best  # 严格模式：不符合格式不输出


def clean_code_candidates(text: str) -> list:
    """在 clean_code 基础上，对第二段歧义字符（1↔I、0↔O、2↔Z、l→I）生成候选编码。

    返回列表，首项为原样结果（与 clean_code 一致），其余为替换候选；
    第二段无歧义字符时只返回 [原样]。用于"OCR 把 I 识别成 1"类问题的
    二次裁决（配合 BOM 已知编码自动纠正）。
    """
    import itertools
    base = clean_code(text)
    if not base:
        return []
    parts = base.split(".")
    seg = parts[1]
    options = []
    has_ambig = False
    for ch in seg:
        opts = [ch]
        alt = _SECOND_AMBIG.get(ch)
        if alt and alt not in opts:
            opts.append(alt)
            has_ambig = True
        options.append(opts)
    if not has_ambig:
        return [base]
    out = [base]
    for combo in itertools.product(*options):
        cand = f"{parts[0]}.{''.join(combo)}.{parts[2]}.{parts[3]}.{parts[4]}"
        if cand != base and _STRICT.match(cand):
            out.append(cand)
    return out


def ocr_material_code(rectified: np.ndarray, xyxy: np.ndarray,
                      client) -> dict:
    """用 CZUR 插件 OCR 识别编码区域（多次调用 + 多数投票，抗单次随机误差）。

    Args:
        rectified: 转正图
        xyxy: 编码框（转正图坐标）
        client: 已连接并初始化的 CZURClient
    Returns:
        {text: 清洗后的编码, raw: 插件原始文本, error}
    """
    # 单次调用：scale=2 + 中英语言为验证过的最佳组合
    # （插件 OCR 同参数确定性输出，多次调用无投票价值）
    crop = crop_region(rectified, xyxy, scale=2)
    tmp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                       "output", "_czur_ocr_tmp.png")
    tmp = os.path.abspath(tmp)
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    cv2.imwrite(tmp, crop)
    res = client.ocr_text_ex(tmp, language="ChinesePRC,English")
    raw = res.get("result") or ""
    return {"text": clean_code(raw), "raw": raw.strip(), "error": res.get("error"),
            "candidates": clean_code_candidates(raw)}


def paddle_material_code(rectified: np.ndarray, xyxy: np.ndarray) -> dict:
    """用 PaddleOCR（本地模型）识别编码区域，返回与 ocr_material_code 同构的结果。

    不依赖 CZUR 插件/连接；复用同一套裁剪、格式校验与候选生成逻辑。
    引擎已由启动预热或首次调用加载为模块单例。若引擎尚未就绪（预热未完成），
    会短暂等待引擎加载完成后再识别——避免对 6~7s 的模型加载做重复尝试。
    """
    from src.paddle_ocr import ocr_image_crop, wait_engine_ready, _get_engine
    crop = _prepare_crop(rectified, xyxy)
    raw = ""
    # 先确保引擎被触发加载（预热线程可能仍在跑），再等待它就绪——
    # 若只 wait 而无人触发加载，会空等 12s（本调用自身不点着引擎）。
    _get_engine()  # 触发（若已由预热加载则秒回）
    if not wait_engine_ready(timeout=15.0):
        return {"text": "", "raw": "", "error": "PaddleOCR 引擎未就绪",
                "candidates": []}
    try:
        raw = (ocr_image_crop(crop) or "").strip()
    except Exception:
        raw = ""
    return {"text": clean_code(raw), "raw": raw,
            "error": None if raw else "识别为空",
            "candidates": clean_code_candidates(raw)}


def rapid_material_code(rectified: np.ndarray, xyxy: np.ndarray) -> dict:
    """用 RapidOCR（onnxruntime，本地）识别编码区域，返回同构结果。

    与 paddle_material_code 完全同构：同一套裁剪/自适应倍率、格式校验与候选逻辑，
    仅引擎不同。优势：CPU 上更快、模型不依赖 weights/paddlex_cache
    （天然绕开 Paddle 模型缓存权限损坏的隐患）。
    """
    from src.rapid_ocr import ocr_image_crop, wait_engine_ready, _get_engine
    crop = _prepare_crop(rectified, xyxy)
    raw = ""
    _get_engine()  # 触发加载（若已由预热加载则秒回）
    if not wait_engine_ready(timeout=20.0):
        return {"text": "", "raw": "", "error": "RapidOCR 引擎未就绪",
                "candidates": []}
    try:
        raw = (ocr_image_crop(crop) or "").strip()
    except Exception:
        raw = ""
    return {"text": clean_code(raw), "raw": raw,
            "error": None if raw else "识别为空",
            "candidates": clean_code_candidates(raw)}
