"""代理库：保存 / 导入 / 测试 / 绑定代理（对应 Prism 的 proxy-library）。

存储：<vault>/proxy-library.json
条目：{id, name, protocol, host, port, username, password, tags, enabled, createdAt, lastTest}
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from . import geoip

SCHEMA_VERSION = 1
ALLOWED_PROTOCOLS = {"http", "https", "socks4", "socks5"}


def _now() -> int:
    return int(time.time() * 1000)


def normalize_protocol(p: str | None) -> str:
    p = (p or "http").strip().lower()
    if p not in ALLOWED_PROTOCOLS:
        raise ValueError(f"不支持的代理协议: {p!r}")
    return p


def build_url(entry: dict[str, Any]) -> str:
    """拼出带认证的代理 URL（供桥接 / geoip 用）。"""
    proto = normalize_protocol(entry.get("protocol"))
    host = str(entry.get("host") or "").strip()
    port = int(entry.get("port") or 0)
    if not host or not (1 <= port <= 65535):
        raise ValueError("代理地址/端口无效")
    auth = ""
    if entry.get("username") or entry.get("password"):
        from urllib.parse import quote

        auth = f"{quote(str(entry.get('username') or ''))}:{quote(str(entry.get('password') or ''))}@"
    host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"{proto}://{auth}{host_part}:{port}"


def parse_proxy_line(line: str) -> dict[str, Any] | None:
    """解析一行代理文本。支持：
      http://user:pass@host:port
      host:port
      host:port:user:pass
      user:pass@host:port
    解析不了返回 None。
    """
    from urllib.parse import urlparse

    s = (line or "").strip()
    if not s or s.startswith("#"):
        return None
    if "://" in s:
        try:
            u = urlparse(s)
            if not u.hostname or not u.port:
                return None
            return {
                "protocol": (u.scheme or "http").lower(),
                "host": u.hostname,
                "port": int(u.port),
                "username": u.username or "",
                "password": u.password or "",
            }
        except Exception:
            return None
    # 无协议：尝试 host:port:user:pass 或 host:port / user:pass@host:port
    if "@" in s:
        auth, hostport = s.rsplit("@", 1)
        parts = hostport.rsplit(":", 1)
        if len(parts) != 2:
            return None
        user, _, pwd = auth.partition(":")
        try:
            port = int(parts[1])
        except ValueError:
            return None
        return {"protocol": "http", "host": parts[0], "port": port,
                "username": user, "password": pwd}
    parts = s.split(":")
    try:
        if len(parts) == 2:
            return {"protocol": "http", "host": parts[0], "port": int(parts[1]),
                    "username": "", "password": ""}
        if len(parts) == 4:
            return {"protocol": "http", "host": parts[0], "port": int(parts[1]),
                    "username": parts[2], "password": parts[3]}
    except ValueError:
        return None
    return None


class ProxyLibrary:
    def __init__(self, vault: Path):
        self.vault = Path(vault)
        self.path = self.vault / "proxy-library.json"
        self._lock = threading.RLock()
        self._items: dict[str, dict[str, Any]] = {}
        self._load()

    # ---------- 存储 ----------
    def _load(self) -> None:
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("proxies"), list):
                    for item in data["proxies"]:
                        if isinstance(item, dict) and item.get("id"):
                            self._items[item["id"]] = item
            except FileNotFoundError:
                pass
            except Exception:
                pass

    def _save(self) -> None:
        with self._lock:
            self.vault.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            data = {"schemaVersion": SCHEMA_VERSION, "proxies": list(self._items.values())}
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    # ---------- CRUD ----------
    def list(self) -> list[dict[str, Any]]:
        return [dict(x) for x in self._items.values()]

    def get(self, pid: str) -> dict[str, Any] | None:
        item = self._items.get(pid)
        return dict(item) if item else None

    def add(self, draft: dict[str, Any]) -> dict[str, Any]:
        protocol = normalize_protocol(draft.get("protocol"))
        host = str(draft.get("host") or "").strip()
        port = int(draft.get("port") or 0)
        if not host or not (1 <= port <= 65535):
            raise ValueError("代理地址/端口无效")
        item = {
            "id": uuid.uuid4().hex[:12],
            "name": str(draft.get("name") or f"{protocol}://{host}:{port}"),
            "protocol": protocol,
            "host": host,
            "port": port,
            "username": str(draft.get("username") or ""),
            "password": str(draft.get("password") or ""),
            "tags": [str(t) for t in (draft.get("tags") or [])],
            "enabled": bool(draft.get("enabled", True)),
            "createdAt": _now(),
            "lastTest": None,
        }
        self._items[item["id"]] = item
        self._save()
        return dict(item)

    def update(self, pid: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cur = self._items.get(pid)
            if not cur:
                raise KeyError("代理不存在")
            item = dict(cur)
            for key in ("name", "protocol", "host", "port", "username", "password", "tags", "enabled"):
                if key in patch:
                    if key == "port":
                        item[key] = int(patch[key])
                    elif key == "enabled":
                        item[key] = bool(patch[key])
                    elif key == "tags":
                        item[key] = [str(t) for t in (patch[key] or [])]
                    elif key == "protocol":
                        item[key] = normalize_protocol(patch[key])
                    else:
                        item[key] = str(patch[key] or "")
            self._items[pid] = item
            self._save()
            return dict(item)

    def remove(self, pid: str) -> bool:
        with self._lock:
            if pid in self._items:
                del self._items[pid]
                self._save()
                return True
            return False

    # ---------- 导入 ----------
    def import_text(self, text: str) -> list[dict[str, Any]]:
        created: list[dict[str, Any]] = []
        for line in (text or "").splitlines():
            parsed = parse_proxy_line(line)
            if not parsed:
                continue
            try:
                created.append(self.add(parsed))
            except ValueError:
                continue
        return created

    # ---------- 测试 ----------
    def test(self, pid: str, timeout: float = 6.0) -> dict[str, Any]:
        item = self._items.get(pid)
        if not item:
            raise KeyError("代理不存在")
        t0 = time.time()
        try:
            url = build_url(item)
        except ValueError as exc:
            result = {"ok": False, "error": str(exc), "latencyMs": 0}
        else:
            ident = geoip.resolve(
                url, url="http://ip-api.com/json/?fields=status,country,countryCode,timezone,lat,lon,query",
                timeout=timeout,
            )
            latency = int((time.time() - t0) * 1000)
            if ident:
                result = {
                    "ok": True, "latencyMs": latency, "ip": ident.get("ip"),
                    "country": ident.get("country"), "timezone": ident.get("timezone"),
                }
            else:
                result = {"ok": False, "error": "探测失败", "latencyMs": latency}
        result["checkedAt"] = _now()
        with self._lock:
            if pid in self._items:
                self._items[pid]["lastTest"] = result
                self._save()
        return result
