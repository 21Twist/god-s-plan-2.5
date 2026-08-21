"""CZUR 成者扫描仪插件 WebSocket 客户端（不依赖浏览器）。

协议来源：CZURPluginDemo(支持三代社保卡).htm
- 命令通道: ws://127.0.0.1:25014/
- 请求 JSON {id: N, ...}，响应 JSON 按 id 分发（请求+1 为响应 id）
  - id=1 Initialize(license)      → 响应 2
  - id=3 Deinitialize             → 响应 4
  - id=9 OpenDevice(index)        → 响应 10
  - id=68 GrabBase64(...)         → 响应 69
"""
from __future__ import annotations

import json
import time

import websocket

CMD_URL = "ws://127.0.0.1:25014/"
MC_URL = "ws://127.0.0.1:9999/"
SC_URL = "ws://127.0.0.1:10001/"
IR_URL = "ws://127.0.0.1:10002/"


class CZURClient:
    def __init__(self, url: str = CMD_URL, timeout: float = 15.0):
        self.url = url
        self.timeout = timeout
        self.ws: websocket.WebSocket | None = None
        self.extra: list[websocket.WebSocket] = []  # mc/sc/ir 视频流连接

    def connect(self) -> None:
        self.ws = websocket.create_connection(self.url, timeout=self.timeout)
        print(f"[CZUR] 已连接指令服务器 {self.url}")

    def connect_all(self) -> None:
        """按官方 Demo 流程连接全部服务器：指令/主头/副头/红外。"""
        self.connect()
        for tag, u in (("主头", MC_URL), ("副头", SC_URL), ("红外", IR_URL)):
            try:
                ws = websocket.create_connection(u, timeout=self.timeout)
                self.extra.append(ws)
                print(f"[CZUR] 已连接{tag}服务器 {u}")
            except Exception as e:
                print(f"[CZUR] 连接{tag}服务器失败: {e}")

    def close(self) -> None:
        for ws in self.extra:
            try:
                ws.close()
            except Exception:
                pass
        self.extra = []
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
            self.ws = None

    def _send(self, payload: dict, timeout: float | None = None) -> dict:
        assert self.ws, "未连接"
        self.ws.send(json.dumps(payload))
        # 循环接收直到拿到对应响应（响应 id = 请求 id + 1）
        want = payload["id"] + 1
        deadline = time.time() + (timeout if timeout is not None else self.timeout)
        while time.time() < deadline:
            raw = self.ws.recv()
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if obj.get("id") == want:
                return obj
        raise TimeoutError(f"等待响应 id={want} 超时")

    def wait_event(self, ids: tuple, timeout: float | None = None) -> dict:
        """接收下一条匹配指定 id 的消息（用于异步通知如 318/331）。"""
        assert self.ws, "未连接"
        deadline = time.time() + (timeout or self.timeout)
        while time.time() < deadline:
            try:
                raw = self.ws.recv()
            except websocket.WebSocketTimeoutException:
                raise TimeoutError(f"等待事件 id in {ids} 超时")
            except Exception:
                raise
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if obj.get("id") in ids:
                return obj
        raise TimeoutError(f"等待事件 id in {ids} 超时")

    def wait_dataready(self, timeout: float = 10.0) -> dict | None:
        """等待视频帧就绪事件（id=331）。"""
        try:
            return self.wait_event((331,), timeout)
        except TimeoutError:
            return None

    def initialize(self, license: str = "") -> dict:
        return self._send({"id": 1, "license": license})

    def deinitialize(self) -> dict:
        return self._send({"id": 3})

    def open_device(self, index: int = 0) -> dict:
        return self._send({"id": 9, "index": index})

    def ocr_text_ex(self, filepath: str, language: str = "ChinesePRC,English",
                    timeout: float = 30.0) -> dict:
        """OCR 识别图像返回文本（id=157 → 响应 158 确认 → 异步 307 结果）。

        Returns: {error, result}（result 为识别文本）
        """
        assert self.ws, "未连接"
        payload = {"id": 157, "images": [{"file": filepath}], "language": language}
        self.ws.send(json.dumps(payload))
        deadline = time.time() + timeout
        got_ack = False
        while time.time() < deadline:
            try:
                raw = self.ws.recv()
            except websocket.WebSocketTimeoutException:
                break
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            i = obj.get("id")
            if i == 307:  # CZUR_ID_OCR 结果通知（type=5 文本）
                return {"error": obj.get("error"), "result": obj.get("result"),
                        "type": obj.get("type")}
            if i == 158:  # 确认
                got_ack = True
                if obj.get("error") != 0:
                    return {"error": obj.get("error"), "result": None, "type": None}
        return {"error": -1 if got_ack else -2, "result": None, "type": None}

    def grab_image(self, filename: str, index: int = 0, dpi: int = 300,
                   color: int = 3, round_: int = 0, adjust: int = 0,
                   bcr: int = 0, bpd: int = 0, quality: int = 90,
                   compress: int = 1,
                   attempts: int = 10, wait_s: float = 1.0) -> dict:
        """抓图并保存为图像文件（id=13 → 响应 14）。

        color: 0彩色 1彩色优化 2灰度 3黑白 4证件底纹 5白纸印章 6自动优化
        error=50（图像未就绪）时自动重发。
        """
        payload = {
            "id": 13, "index": index, "file": filename, "dpi": dpi,
            "color": color, "round": round_, "adjust": adjust, "bcr": bcr,
            "bpd": bpd, "quality": quality, "compress": compress,
        }
        last = None
        for _ in range(attempts):
            last = self._send(payload)
            if last.get("error") != 50:
                return last
            time.sleep(wait_s)
        return last

    def grab_base64(self, index: int = 0, dpi: int = 300, color: int = 0,
                    round_: int = 0, adjust: int = 0, bcr: int = 0,
                    bpd: int = 0, quality: int = 90,
                    attempts: int = 10, wait_s: float = 1.0) -> dict:
        """抓取图像：发送 id=68，循环接收直到 id=318（CZUR_ID_BASE64，含 b641）。

        - id=69 error=0：抓图确认，继续等 318
        - id=69 error=50：图像未就绪，重发 68
        - id=318 error=0：成功，jsonObj.b641 = base64 JPG
        """
        assert self.ws, "未连接"
        payload = {
            "id": 68, "index": index, "dpi": dpi, "color": color,
            "round": round_, "adjust": adjust, "bcr": bcr, "bpd": bpd,
            "quality": quality,
        }
        last = None
        for _ in range(attempts):
            self.ws.send(json.dumps(payload))
            deadline = time.time() + self.timeout
            got_ack = False
            while time.time() < deadline:
                try:
                    raw = self.ws.recv()
                except Exception:
                    break
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                i = obj.get("id")
                if i == 318 and obj.get("error") == 0:
                    return obj                      # 拿到 base64 图像数据
                if i == 69:
                    last = obj
                    if obj.get("error") == 0:
                        got_ack = True              # 抓图确认，继续等 318
                    else:
                        break                       # 未就绪，重发 68
                # 其他消息（331 等）忽略
            if got_ack:
                # 已确认但 318 未到，继续等待一轮
                deadline2 = time.time() + self.timeout
                while time.time() < deadline2:
                    try:
                        raw = self.ws.recv()
                    except Exception:
                        break
                    try:
                        obj = json.loads(raw)
                    except Exception:
                        continue
                    if obj.get("id") == 318 and obj.get("error") == 0:
                        return obj
            time.sleep(wait_s)
        return last or {"error": -1, "id": 69}


if __name__ == "__main__":
    c = CZURClient()
    try:
        c.connect()
        print("initialize:", c.initialize())
        print("open_device:", c.open_device(index=0))
        resp = c.grab_base64()
        print("grab_base64 响应键:", list(resp.keys()))
        for k, v in resp.items():
            if isinstance(v, str) and len(v) > 100:
                print(f"  {k}: <字符串 {len(v)} 字符> 开头: {v[:40]}...")
            else:
                print(f"  {k}: {v}")
    finally:
        c.close()
