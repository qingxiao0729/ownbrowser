"""本地自动化 API（对应 Prism Pro 的「本地自动化 API」付费能力）。

设计：
  - 只监听 127.0.0.1，随机端口
  - 启动时生成 accessToken（43~128 字符 base64url），所有请求必须带
    Authorization: Bearer <token>
  - 接口是 JSON-RPC 风格的 POST /v1/call，方法名与 Prism 的 automation API 对齐：
      profiles.list / profiles.status / profiles.create / profiles.createBatch /
      profiles.launch / profiles.close
  - 每次调用都写审计日志（logs/automation-audit.jsonl）
  - 单实例：已经在跑时再 start 会报错（需先 stop）
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .pages import PageError

ACCESS_TOKEN_RE = r"^[A-Za-z0-9_-]{43,128}$"

ALLOWED_METHODS = {
    "profiles.list",
    "profiles.status",
    "profiles.create",
    "profiles.createBatch",
    "profiles.launch",
    "profiles.close",
}


class AutomationError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


def _audit_record(vault: Path, event: dict[str, Any]) -> None:
    try:
        p = Path(vault) / "logs" / "automation-audit.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size >= 10 * 1024 * 1024:
            p.replace(p.with_name(p.name + ".previous"))
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"schemaVersion": 1, "occurredAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **event}, ensure_ascii=False) + "\n")
    except Exception:
        pass


class AutomationApi:
    """一个受 token 保护的 127.0.0.1 HTTP 服务。"""

    def __init__(self, store, sessions, vault: Path, port: int = 0, host: str | None = None):
        self.store = store
        self.sessions = sessions
        self.vault = Path(vault)
        self.host = str(host or os.environ.get("OB_AUTOMATION_HOST") or "127.0.0.1").strip() or "127.0.0.1"
        if port:
            self.port = int(port)
        else:
            try:
                self.port = int(os.environ.get("OB_AUTOMATION_PORT") or 0)
            except ValueError:
                self.port = 0
        self.access_token = ""
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.started_at: float | None = None
        self._starting = False
        self._lock = threading.RLock()

    # ---------- 生命周期 ----------
    def status(self) -> dict[str, Any]:
        return {
            "state": "running" if self.server else "stopped",
            "endpoint": f"http://{self.host}:{self.port}" if self.server else None,
            "hasToken": bool(self.access_token),
            "startedAt": self.started_at,
        }

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self.server:
                raise AutomationError("ALREADY_RUNNING", "本地自动化 API 已经在运行；如需新令牌，请先停止后重新启动")
            self.access_token = secrets.token_urlsafe(32)
            handler = self._make_handler()
            self.server = ThreadingHTTPServer((self.host, self.port), handler)
            self.server.daemon_threads = True
            self.port = self.server.server_address[1]
            self.thread = threading.Thread(target=self.server.serve_forever, name="ob-automation", daemon=True)
            self.thread.start()
            self.started_at = time.time()
            _audit_record(self.vault, {"action": "api-start", "outcome": "success", "port": self.port})
            return self.status()

    def stop(self, emergency: bool = False) -> dict[str, Any]:
        with self._lock:
            srv = self.server
            self.server = None
            if srv:
                try:
                    srv.shutdown()
                    srv.server_close()
                except Exception:
                    pass
            self.access_token = ""
            self.started_at = None
            _audit_record(self.vault, {"action": "api-stop", "outcome": "success", "emergency": emergency})
            return self.status()

    # ---------- 分发 ----------
    def _authorized(self, header: str | None) -> bool:
        if not self.access_token or not header:
            return False
        parts = header.split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return False
        token = parts[1].strip()
        if len(token) < 43:
            return False
        return secrets.compare_digest(token, self.access_token)

    def call(self, method: Any, params: dict[str, Any] | None) -> Any:
        params = params or {}
        if method not in ALLOWED_METHODS:
            raise AutomationError("METHOD_NOT_ALLOWED", "方法不在白名单中", retryable=False)
        if method == "profiles.list":
            return [
                {"id": p.id, "name": p.name, "tags": p.tags,
                 "running": self.sessions.is_running(p.id)}
                for p in self.store.list()
            ]
        profile_id = params.get("profileId")
        if method == "profiles.create":
            fp_data = params.get("input") or {}
            from .models import Profile
            from .randomize import random_fingerprint
            prof = Profile(name=str(fp_data.get("name") or "API 环境"),
                           notes=str(fp_data.get("notes") or ""),
                           fingerprint=random_fingerprint(seed=None))
            if isinstance(fp_data.get("fingerprint"), dict):
                from .models import Fingerprint
                prof.fingerprint = Fingerprint.from_dict(fp_data["fingerprint"])
            self.store.save(prof)
            return {"id": prof.id, "name": prof.name, "tags": prof.tags, "running": False}
        if method == "profiles.createBatch":
            items = params.get("input") or []
            if not isinstance(items, list):
                raise AutomationError("INVALID_PARAMS", "批量创建参数无效")
            created = []
            for item in items[:200]:
                created.append(self.call("profiles.create", {"input": item if isinstance(item, dict) else {}}))
            return {"profiles": created, "count": len(created)}
        if not isinstance(profile_id, str) or not profile_id:
            raise AutomationError("INVALID_PARAMS", "环境 ID 无效")
        prof = self.store.get(profile_id)
        if not prof:
            raise AutomationError("NOT_FOUND", "环境不存在")
        if method == "profiles.status":
            return {"id": prof.id, "name": prof.name, "tags": prof.tags,
                    "running": self.sessions.is_running(prof.id)}
        if method == "profiles.launch":
            self.sessions.launch(profile_id)
            return {"id": prof.id, "name": prof.name, "tags": prof.tags, "running": True}
        if method == "profiles.close":
            self.sessions.close(profile_id)
            return {"id": prof.id, "name": prof.name, "tags": prof.tags, "running": False}
        raise AutomationError("METHOD_NOT_ALLOWED", "方法不在白名单中")

    # ---------- HTTP ----------
    def _make_handler(self):
        api = self

        class H(BaseHTTPRequestHandler):
            server_version = "OwnBrowserAutomation/1.0"

            def log_message(self, *args):  # 安静
                pass

            def _send(self, status: int, data: Any) -> None:
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except Exception:
                    pass

            def _reply(self, rid: Any, result: Any = None, error: dict[str, Any] | None = None) -> None:
                payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rid}
                if error is not None:
                    payload["error"] = error
                else:
                    payload["result"] = result
                self._send(200, payload)

            def do_GET(self) -> None:
                if self.path == "/v1/health":
                    return self._send(200, {"status": "ok", "service": "ownbrowser-automation"})
                self._send(404, {"error": {"code": "NOT_FOUND", "message": "not found"}})

            def do_POST(self) -> None:
                if self.path != "/v1/call":
                    return self._send(404, {"error": {"code": "NOT_FOUND", "message": "not found"}})
                if not api._authorized(self.headers.get("Authorization")):
                    _audit_record(api.vault, {"action": "api-call", "outcome": "denied", "detail": "bad token"})
                    return self._send(401, {"jsonrpc": "2.0", "error": {"code": "UNAUTHORIZED", "message": "invalid access token"}})
                n = int(self.headers.get("Content-Length") or 0)
                if n <= 0 or n > 2 * 1024 * 1024:
                    return self._send(400, {"jsonrpc": "2.0", "error": {"code": "INVALID_REQUEST", "message": "body required"}})
                try:
                    req = json.loads(self.rfile.read(n).decode("utf-8"))
                except Exception:
                    return self._send(400, {"jsonrpc": "2.0", "error": {"code": "PARSE_ERROR", "message": "invalid json"}})
                rid = req.get("id")
                method = req.get("method")
                params = req.get("params") or {}
                if not isinstance(params, dict):
                    return self._send(400, {"jsonrpc": "2.0", "id": rid, "error": {"code": "INVALID_PARAMS", "message": "params must be object"}})
                try:
                    result = api.call(method, params)
                    _audit_record(api.vault, {"action": str(method), "outcome": "success"})
                    return self._reply(rid, result=result)
                except AutomationError as exc:
                    _audit_record(api.vault, {"action": str(method), "outcome": "failure", "detail": exc.message})
                    return self._reply(rid, error={"code": exc.code, "message": exc.message, "retryable": exc.retryable})
                except PageError as exc:
                    _audit_record(api.vault, {"action": str(method), "outcome": "failure", "detail": str(exc)})
                    return self._reply(rid, error={"code": "PAGE_ERROR", "message": str(exc)})
                except Exception as exc:  # noqa: BLE001
                    _audit_record(api.vault, {"action": str(method), "outcome": "failure", "detail": str(exc)[:300]})
                    return self._reply(rid, error={"code": "INTERNAL", "message": str(exc)[:300]})

        return H


class McpPermissions:
    """MCP 全局策略 + 每个环境的开关（落盘 permissions.json）。"""

    def __init__(self, vault: Path):
        self.path = Path(vault) / "mcp" / "permissions.json"
        self._lock = threading.RLock()
        self._policy: dict[str, Any] = {
            "enabled": True,
            "allowProfileCreation": False,
            "profiles": {},
        }
        self.load()

    def load(self) -> None:
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._policy = {
                        "enabled": bool(data.get("enabled", True)),
                        "allowProfileCreation": bool(data.get("allowProfileCreation", False)),
                        "profiles": dict(data.get("profiles") or {}),
                    }
            except FileNotFoundError:
                pass
            except Exception:
                pass

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self._policy, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)

    def get_policy(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._policy))

    def set_policy(self, enabled: bool | None = None, allow_profile_creation: bool | None = None) -> dict[str, Any]:
        with self._lock:
            if enabled is not None:
                self._policy["enabled"] = bool(enabled)
            if allow_profile_creation is not None:
                self._policy["allowProfileCreation"] = bool(allow_profile_creation)
            self.save()
            return self.get_policy()

    def enabled(self, profile_id: str) -> bool:
        with self._lock:
            return bool(self._policy["profiles"].get(profile_id))

    def set_profile(self, profile_id: str, enabled: bool) -> None:
        with self._lock:
            self._policy["profiles"][profile_id] = bool(enabled)
            self.save()
