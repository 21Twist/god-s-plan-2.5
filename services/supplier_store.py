# -*- coding: utf-8 -*-
"""供应商存储：名称 + 本地路径，存 data/suppliers.json。"""
from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime
from typing import List, Optional

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
SUPPLIERS_FILE = os.path.join(DATA_DIR, "suppliers.json")

_lock = threading.Lock()


def _load_raw() -> list:
    try:
        with open(SUPPLIERS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _save_raw(items: list) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(SUPPLIERS_FILE, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


def list_suppliers() -> List[dict]:
    with _lock:
        return _load_raw()


def get_supplier(supplier_id: str) -> Optional[dict]:
    with _lock:
        for s in _load_raw():
            if s.get("id") == supplier_id:
                return s
    return None


def add_supplier(name: str, path: str) -> dict:
    name = (name or "").strip()
    path = (path or "").strip()
    item = {
        "id": uuid.uuid4().hex,
        "name": name,
        "path": path,
        "created": datetime.now().isoformat(timespec="seconds"),
    }
    with _lock:
        items = _load_raw()
        # 同名则更新
        for i, s in enumerate(items):
            if s.get("name") == name:
                items[i] = item
                _save_raw(items)
                return item
        items.append(item)
        _save_raw(items)
    return item


def update_supplier(supplier_id: str, name: str, path: str) -> Optional[dict]:
    name = (name or "").strip()
    path = (path or "").strip()
    with _lock:
        items = _load_raw()
        for s in items:
            if s.get("id") == supplier_id:
                s["name"] = name
                s["path"] = path
                _save_raw(items)
                return s
    return None


def delete_supplier(supplier_id: str) -> bool:
    with _lock:
        items = _load_raw()
        new_items = [s for s in items if s.get("id") != supplier_id]
        if len(new_items) == len(items):
            return False
        _save_raw(new_items)
        return True
