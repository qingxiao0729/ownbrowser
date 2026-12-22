"""极简 Chrome DevTools Protocol 客户端（同步，基于 websocket-client）。

只做本项目需要的事：发命令、等响应、接收事件、evaluate。
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable

import websocket


class CdpError(Exception):
    pass


class Cdp:
    def __init__(self, ws_url: str, timeout: float = 15.0):
        self.ws_url = ws_url
        self._ws = websocket.create_connection(ws_url, timeout=timeout)
        self._next_id = 0
        self._lock = threading.RLock()
        self.events: list[dict[str, Any]] = []
        self._listeners: dict[str, list[Callable[[dict[str, Any]], None]]] = {}

    # ---- 事件 ----
    def on(self, method: str, cb: Callable[[dict[str, Any]], None]) -> None:
        self._listeners.setdefault(method, []).append(cb)

    def _dispatch(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        for cb in self._listeners.get(method or "", []):
            try:
                cb(msg)
            except Exception:
                pass

    # ---- 发送 ----
    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            mid = self._next_id
            payload = json.dumps({"id": mid, "method": method, "params": params or {}})
            self._ws.settimeout(timeout)
            self._ws.send(payload)

            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    raw = self._ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                except Exception as exc:  # 连接断了
                    raise CdpError(f"websocket error while waiting {method}: {exc}") from exc
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if "id" in msg:
                    if msg.get("id") != mid:
                        continue  # 其它命令的响应（不该出现，忽略）
                    if "error" in msg:
                        raise CdpError(f"{method}: {msg['error']}")
                    return msg.get("result", {})
                # 事件
                self.events.append(msg)
                self._dispatch(msg)
            raise CdpError(f"timeout waiting response for {method}")

    def drain_events(self, timeout: float = 0.04, max_events: int = 32) -> int:
        """短超时抽干已到达的异步 CDP 事件（如 Runtime.bindingCalled），不阻塞命令通道。"""
        count = 0
        with self._lock:
            deadline = time.time() + max(0.005, float(timeout))
            while count < max_events:
                rem = deadline - time.time()
                if rem <= 0:
                    break
                try:
                    self._ws.settimeout(min(0.04, rem))
                    raw = self._ws.recv()
                except websocket.WebSocketTimeoutException:
                    break
                except Exception:
                    break
                if not raw:
                    break
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                if "id" not in msg:
                    self.events.append(msg)
                    self._dispatch(msg)
                    count += 1
        return count

    # ---- 便捷 ----
    def evaluate(self, expression: str, await_promise: bool = True) -> Any:
        r = self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": await_promise,
                "returnByValue": True,
            },
        )
        if "exceptionDetails" in r:
            raise CdpError(f"evaluate exception: {r['exceptionDetails'].get('text')}")
        return r.get("result", {}).get("value")

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            pass
