# -*- coding: utf-8 -*-
"""全局配置存储：资料库文件夹、BOM 文件夹、年份筛选、当前供应商，存 data/config.json。"""
from __future__ import annotations

import json
import os
import threading

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")

_lock = threading.Lock()

# 默认资料库文件夹：优先桌面 BOM 文件夹，否则用户桌面
_DESKTOP = os.path.join(os.path.expanduser("~"), "Desktop")
_BOM_DEFAULT = os.path.join(_DESKTOP, "BOM本地桌面文件夹")

DEFAULT_CONFIG = {
    "library_folder": _BOM_DEFAULT if os.path.isdir(_BOM_DEFAULT) else "",
    "bom_folder": "",
    "year_filter": "全部",
    "current_supplier_id": None,
    # 识别引擎: "rapid"=RapidOCR(onnxruntime, 默认)/"paddle"=PaddleOCR/"plugin"=CZUR 插件 OCR
    "ocr_engine": "rapid",
    # RapidOCR 计算设备（仅 rapid 生效）: "auto"=CUDA 优先失败回落 CPU(默认)/
    # "gpu"=优先 CUDA/"cpu"=纯 CPU（无独显/核显电脑选此项）
    "ocr_device": "auto",
    # 去尾匹配模式（v1.4.6）: True 时识别结果照常显示完整编码，但检索 BOM/资料库
    # 忽略末位"修订字母"（图纸人工易错），命中后以 BOM 里的编码为准写 Excel/反馈
    "collect_tail_strip": False,
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    with _lock:
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in cfg})
        except (OSError, json.JSONDecodeError):
            pass
    return cfg


def save_config(cfg: dict) -> dict:
    merged = dict(DEFAULT_CONFIG)
    merged.update({k: v for k, v in cfg.items() if k in merged})
    os.makedirs(DATA_DIR, exist_ok=True)
    with _lock:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)
    return merged
