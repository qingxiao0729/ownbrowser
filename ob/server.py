"""HTTP API + 静态管理界面（标准库 http.server，零额外依赖）。

接口：
  GET    /api/profiles
  POST   /api/profiles                  {name, notes?, fingerprint?}
  GET    /api/profiles/<id>
  PUT    /api/profiles/<id>              {name?, notes?, tags?, fingerprint?}
  DELETE /api/profiles/<id>
  POST   /api/profiles/<id>/duplicate
  POST   /api/profiles/<id>/launch      {url?}
  POST   /api/profiles/<id>/close
  POST   /api/profiles/<id>/navigate    {url}
  POST   /api/profiles/<id>/apply
  GET    /api/profiles/<id>/probe
  GET    /api/profiles/<id>/status
  GET    /api/running
  GET    /api/health
  POST   /api/fingerprint/generate      {based_on?, name?}
"""

from __future__ import annotations

import json
import re
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import __version__
from . import cloud
from .auth import AuthManager
from .automation import AutomationApi, AutomationError, McpPermissions
from .models import Fingerprint, Profile, ScreenSpec, WindowSpec, WebGLSpec, ProxySpec
from .proxylib import ProxyLibrary
from .extensions import ExtensionStore
from .kernels_manager import KernelManager
from .mcp import McpSessionStore
from .paths import app_root, resource_root
from .scheduler import AuditLog, SchedulerManager, TaskStore
from .session import LaunchError, SessionManager
from .store import ProfileStore
from .windowsync import WindowSyncManager
from . import randomize

_res_static = resource_root() / "static"
STATIC_DIR = _res_static if _res_static.is_dir() else (app_root() / "static")

SEED_PROFILES = [
    ("Windows-办公", "Windows 10 · 1920x1080 · 中文", "Asia/Shanghai", "zh-CN", "Windows", "10.0.0", "Win32",
     "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
     ScreenSpec(1920, 1080), WindowSpec(1360, 860), 8, 8),
    ("Windows-游戏本", "Windows 11 · 2560x1440 · en-US", "America/New_York", "en-US", "Windows", "15.0.0", "Win32",
     "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
     ScreenSpec(2560, 1440), WindowSpec(1600, 900), 16, 16),
    ("macOS-日常", "macOS 14 · 2880x1800 · zh-CN", "Asia/Shanghai", "zh-CN", "macOS", "14.5.0", "MacIntel",
     "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
     ScreenSpec(2880, 1800), WindowSpec(1440, 900), 8, 8),
]


class AppState:
    def __init__(self, store: ProfileStore, sessions: SessionManager, auth: AuthManager | None = None):
        self.store = store
        self.sessions = sessions
        self.auth = auth or AuthManager()
        self.lock = threading.RLock()
        self.started_at = time.time()
        vault = store.vault
        self.permissions = McpPermissions(vault)
        self.scheduler = SchedulerManager(
            TaskStore(vault),
            sessions,
            AuditLog(vault),
            poll_interval_s=15.0,
            max_concurrent=2,
        )
        try:
            self.scheduler.start()
        except Exception:
            pass
        self.automation = AutomationApi(store, sessions, vault)
        self.proxies = ProxyLibrary(vault)
        self.extensions = ExtensionStore(vault)
        self.window_sync = WindowSyncManager(store, sessions)
        self.kernels = KernelManager(vault)
        self.mcp_sessions = McpSessionStore(vault)
        self.ui_settings_path = vault / "ui-settings.json"

    def get_ui_settings(self) -> dict[str, Any]:
        with self.lock:
            try:
                data = json.loads(self.ui_settings_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
            return {"language": "zh-CN", "closeToTray": False}

    def set_ui_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        import os
        with self.lock:
            cur = self.get_ui_settings()
            if "language" in patch:
                lang = str(patch["language"] or "").strip()
                if lang not in ("zh-CN", "en-US"):
                    raise ValueError(f"不支持的语言: {lang!r}")
                cur["language"] = lang
            if "closeToTray" in patch:
                cur["closeToTray"] = bool(patch["closeToTray"])
            self.ui_settings_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.ui_settings_path.with_name(self.ui_settings_path.name + ".tmp")
            tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.ui_settings_path)
            return dict(cur)

    def shutdown(self) -> None:
        """优雅关闭后台线程与子服务。"""
        for fn in (
            lambda: self.window_sync.shutdown(),
            lambda: self.scheduler.shutdown(),
            lambda: self.automation.stop(emergency=False),
        ):
            try:
                fn()
            except Exception:
                pass

    def ensure_seed_profiles(self) -> int:
        with self.lock:
            existing = self.store.list()
            if existing:
                return 0
            n = 0
            for name, notes, tz, locale, ua_plat, ua_ver, platform, ua, screen, window, hc, dm in SEED_PROFILES:
                fp = Fingerprint(
                    user_agent=ua,
                    ua_platform=ua_plat,
                    ua_platform_version=ua_ver,
                    platform=platform,
                    timezone=tz,
                    locale=locale,
                    language=locale,
                    languages=[locale] + (["en-US", "en"] if locale != "en-US" else ["en"]),
                    screen=screen,
                    window=window,
                    hardware_concurrency=hc,
                    device_memory=dm,
                    webgl=WebGLSpec(vendor="Google Inc. (Intel)" if "Intel" in ua else "Google Inc. (NVIDIA)",
                                    renderer="ANGLE (Intel, Intel(R) Iris(R) Xe Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)"
                                    if "Intel" in ua else "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
                )
                prof = Profile(name=name, notes=notes, fingerprint=fp)
                self.store.save(prof)
                n += 1
            return n


# ---------------------------------------------------------------- helpers
def _touch_fp(fp: dict[str, Any]) -> dict[str, Any]:
    return Fingerprint.from_dict(fp).to_dict()


def _profile_public(p: Profile) -> dict[str, Any]:
    return p.to_dict()


class Handler(BaseHTTPRequestHandler):
    server_version = f"OwnBrowser/{__version__}"
    state: AppState = None  # type: ignore[assignment]

    # ---------- 基础 ----------
    def log_message(self, fmt: str, *args: Any) -> None:  # 安静一点
        if "/api/" in (args[0] if args else ""):
            pass

    def _send(
        self,
        status: int,
        body: bytes,
        ctype: str = "application/json; charset=utf-8",
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(
        self,
        status: int,
        data: Any,
        extra_headers: list[tuple[str, str]] | None = None,
    ) -> None:
        self._send(
            status,
            json.dumps(data, ensure_ascii=False).encode("utf-8"),
            extra_headers=extra_headers,
        )

    def _is_authenticated(self) -> bool:
        ok, _ = self.state.auth.authenticate_headers(self.headers)
        return ok

    def _is_secure_request(self) -> bool:
        proto = str(self.headers.get("X-Forwarded-Proto") or "").strip().lower()
        return proto == "https"

    def _require_auth(self) -> bool:
        if self._is_authenticated():
            return True
        self._json(
            401,
            {"ok": False, "error": "unauthorized", "authRequired": True},
            extra_headers=[("WWW-Authenticate", 'Bearer realm="OwnBrowser"')],
        )
        return False

    def _error(self, status: int, msg: str, detail: str | None = None) -> None:
        self._json(status, {"ok": False, "error": msg, **({"detail": detail} if detail else {})})

    def _read_json(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    # ---------- 路由 ----------
    def do_GET(self) -> None:
        try:
            path = urlparse(self.path).path
            if path.startswith("/api/"):
                if path == "/api/auth/status":
                    return self._json(200, {"ok": True, **self.state.auth.public_status(self._is_authenticated())})
                if path != "/api/health" and not self._require_auth():
                    return
                return self._api_get(path)
            return self._static(path)
        except Exception:
            traceback.print_exc()
            self._error(500, "internal error")

    def do_POST(self) -> None:
        try:
            path = urlparse(self.path).path
            if path == "/api/auth/login":
                return self._auth_login()
            if path == "/api/auth/logout":
                cookie = self.state.auth.clear_session_cookie(secure=self._is_secure_request())
                return self._json(200, {"ok": True}, extra_headers=[("Set-Cookie", cookie)])
            if not self._require_auth():
                return
            return self._api_post(path)
        except LaunchError as exc:
            self._error(400, str(exc))
        except Exception:
            traceback.print_exc()
            self._error(500, "internal error")

    def _auth_login(self) -> None:
        auth = self.state.auth
        ip = auth.client_ip(self.client_address[0] if self.client_address else None, self.headers)
        if auth.is_rate_limited(ip):
            return self._error(429, "登录失败次数过多，请稍后再试")
        body = self._read_json()
        ok = auth.verify_credentials(
            token=str(body.get("token") or ""),
            username=str(body.get("username") or ""),
            password=str(body.get("password") or ""),
        )
        if not ok:
            auth.record_failure(ip)
            return self._error(401, "访问令牌或账号密码错误")
        auth.clear_failures(ip)
        cookie = auth.make_session_cookie(secure=self._is_secure_request())
        return self._json(
            200,
            {"ok": True, **auth.public_status(True)},
            extra_headers=[("Set-Cookie", cookie)],
        )

    def do_PUT(self) -> None:
        try:
            if not self._require_auth():
                return
            path = urlparse(self.path).path
            m = re.match(r"^/api/profiles/([^/]+)$", path)
            if m:
                return self._update_profile(m.group(1))
            m = re.match(r"^/api/scheduler/tasks/([^/]+)$", path)
            if m:
                try:
                    task = self.state.scheduler.update(m.group(1), self._read_json())
                except KeyError:
                    return self._error(404, "计划任务不存在")
                except (ValueError, RuntimeError) as exc:
                    return self._error(400, str(exc))
                return self._json(200, {"ok": True, "task": task})
            m = re.match(r"^/api/proxies/([^/]+)$", path)
            if m:
                try:
                    item = self.state.proxies.update(m.group(1), self._read_json())
                except KeyError:
                    return self._error(404, "代理不存在")
                except ValueError as exc:
                    return self._error(400, str(exc))
                return self._json(200, {"ok": True, "proxy": item})
            return self._error(404, "not found")
        except Exception:
            traceback.print_exc()
            self._error(500, "internal error")

    def do_DELETE(self) -> None:
        try:
            if not self._require_auth():
                return
            path = urlparse(self.path).path
            m = re.match(r"^/api/profiles/([^/]+)$", path)
            if m:
                pid = m.group(1)
                self.state.sessions.close(pid)
                ok = self.state.store.delete(pid)
                return self._json(200 if ok else 404, {"ok": ok})
            m = re.match(r"^/api/scheduler/tasks/([^/]+)$", path)
            if m:
                try:
                    self.state.scheduler.remove(m.group(1))
                except KeyError:
                    return self._error(404, "计划任务不存在")
                except RuntimeError as exc:
                    return self._error(409, str(exc))
                return self._json(200, {"ok": True})
            m = re.match(r"^/api/proxies/([^/]+)$", path)
            if m:
                ok = self.state.proxies.remove(m.group(1))
                return self._json(200 if ok else 404, {"ok": ok})
            m = re.match(r"^/api/extensions/([^/]+)$", path)
            if m:
                eid = m.group(1)
                ok = self.state.extensions.remove(eid)
                unbound = 0
                if ok:
                    # 扩展删了就顺手从所有 profile 的绑定里摘掉，避免残留 id
                    for prof in self.state.store.list():
                        if eid in (prof.extension_ids or []):
                            prof.extension_ids = [x for x in prof.extension_ids if x != eid]
                            self.state.store.save(prof)
                            unbound += 1
                return self._json(200 if ok else 404, {"ok": ok, "unbound": unbound})
            m = re.match(r"^/api/trash/([^/]+)$", path)
            if m:
                ok = self.state.store.purge(m.group(1))
                return self._json(200 if ok else 404, {"ok": ok})
            m = re.match(r"^/api/backups/([^/]+)$", path)
            if m:
                from urllib.parse import unquote
                from . import backup as backup_mod
                try:
                    ok = backup_mod.delete_backup(self.state.store, unquote(m.group(1)))
                except ValueError as exc:
                    return self._error(400, str(exc))
                return self._json(200 if ok else 404, {"ok": ok})
            m = re.match(r"^/api/kernels/([^/]+)$", path)
            if m:
                try:
                    ok = self.state.kernels.remove(m.group(1), sessions=self.state.sessions)
                except ValueError as exc:
                    return self._error(400, str(exc))
                return self._json(200 if ok else 404, {"ok": ok})
            return self._error(404, "not found")
        except Exception:
            traceback.print_exc()
            self._error(500, "internal error")

    # ---------- GET ----------
    def _api_get(self, path: str) -> None:
        st = self.state
        if path == "/api/health":
            authed = self._is_authenticated()
            if st.auth.enabled and not authed:
                return self._json(200, {
                    "ok": True,
                    "version": __version__,
                    "authEnabled": True,
                    "authenticated": False,
                })
            k = st.sessions.kernel
            return self._json(200, {
                "ok": True, "version": __version__, "uptime": int(time.time() - st.started_at),
                "running": st.sessions.running_ids(), "chrome": st.sessions.chrome_exe,
                "profiles_dir": str(st.store.root),
                "kernel": {
                    "path": k.path, "engine": k.engine, "version": k.version, "native": k.native,
                },
                "kernels_path": str(Path(k.path).parent.parent),
                "authEnabled": st.auth.enabled,
                "authenticated": authed,
                "cloud": cloud.display_status(),
            })
        if path == "/api/running":
            return self._json(200, {"ok": True, "running": [dict(st.sessions.status(pid), id=pid) for pid in st.sessions.running_ids()]})
        if path == "/api/profiles":
            items = []
            for p in st.store.list():
                d = _profile_public(p)
                d["running"] = st.sessions.is_running(p.id)
                items.append(d)
            return self._json(200, {"ok": True, "profiles": items})

        m = re.match(r"^/api/profiles/([^/]+)$", path)
        if m:
            pid = m.group(1)
            p = st.store.get(pid)
            if not p:
                return self._error(404, "profile not found")
            d = _profile_public(p)
            d["running"] = st.sessions.is_running(pid)
            d["status"] = st.sessions.status(pid)
            return self._json(200, {"ok": True, "profile": d})

        m = re.match(r"^/api/profiles/([^/]+)/probe$", path)
        if m:
            return self._json(200, {"ok": True, "probe": st.sessions.probe(m.group(1))})
        m = re.match(r"^/api/profiles/([^/]+)/font-audit$", path)
        if m:
            try:
                return self._json(200, {"ok": True, "audit": st.sessions.font_audit(m.group(1))})
            except Exception as exc:
                return self._error(400, str(exc))
        m = re.match(r"^/api/profiles/([^/]+)/status$", path)
        if m:
            return self._json(200, {"ok": True, "status": st.sessions.status(m.group(1))})
        m = re.match(r"^/api/profiles/([^/]+)/cookies$", path)
        if m:
            from . import cookies as cookies_mod
            try:
                return self._json(200, {"ok": True, "cookies": cookies_mod.export_cookies(st.sessions, m.group(1))})
            except Exception as exc:
                return self._error(400, str(exc))

        # ---- 计划任务（付费能力 1） ----
        if path == "/api/scheduler/status":
            return self._json(200, {"ok": True, **st.scheduler.status()})
        if path == "/api/scheduler/tasks":
            return self._json(200, {"ok": True, "tasks": st.scheduler.list()})

        # ---- 本地自动化 API（付费能力 2） ----
        if path == "/api/automation/status":
            return self._json(200, {"ok": True, "status": st.automation.status()})

        # ---- MCP（付费能力 3） ----
        if path == "/api/mcp/permissions":
            return self._json(200, {"ok": True, "policy": st.permissions.get_policy()})
        if path == "/api/mcp/sessions":
            return self._json(200, {"ok": True, "sessions": st.mcp_sessions.list()})
        # ---- 硬件画像模板 ----
        if path == "/api/hardware-profiles":
            from . import hardware_profiles
            return self._json(200, {"ok": True, "profiles": hardware_profiles.list_profiles()})
        # ---- UI 语言与设置 ----
        if path == "/api/ui-language":
            cfg = st.get_ui_settings()
            return self._json(200, {"ok": True, "language": cfg.get("language") or "zh-CN", "settings": cfg})

        # ---- 代理库 ----
        if path == "/api/proxies":
            return self._json(200, {"ok": True, "proxies": st.proxies.list()})
        # ---- 回收站 ----
        if path == "/api/trash":
            return self._json(200, {"ok": True, "items": st.store.list_trash()})
        # ---- 备份 ----
        if path == "/api/backups":
            from . import backup as backup_mod
            return self._json(200, {"ok": True, "backups": backup_mod.list_backups(st.store),
                                    "dir": str(backup_mod.backups_dir(st.store))})
        # ---- 存储 ----
        if path == "/api/storage":
            from . import storage as storage_mod
            return self._json(200, {"ok": True, **storage_mod.overview(st.store)})
        # ---- 扩展 ----
        if path == "/api/extensions":
            return self._json(200, {"ok": True, "extensions": st.extensions.list()})
        # ---- 窗口同步 ----
        if path == "/api/window-sync/status":
            return self._json(200, {"ok": True, **st.window_sync.status()})
        # ---- 内核管理 ----
        if path == "/api/kernels":
            from urllib.parse import parse_qs
            qs = parse_qs(urlparse(self.path).query)
            refresh = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
            return self._json(200, {"ok": True, **st.kernels.list(sessions=st.sessions, refresh=refresh)})
        # ---- 诊断 ----
        if path == "/api/diagnostics":
            from . import diagnostics as diag_mod
            return self._json(200, {"ok": True, **diag_mod.summary(st.store, st.sessions)})
        if path == "/api/diagnostics/crashes":
            from . import diagnostics as diag_mod
            return self._json(200, {"ok": True, **diag_mod.crash_history(st.store)})
        if path == "/api/diagnostics/storage-health":
            from . import diagnostics as diag_mod
            return self._json(200, {"ok": True, **diag_mod.storage_health(st.store)})
        if path == "/api/diagnostics/session-health":
            from . import diagnostics as diag_mod
            return self._json(200, {"ok": True, **diag_mod.session_health(st.store, st.sessions)})
        return self._error(404, "not found")

    # ---------- POST ----------
    def _api_post(self, path: str) -> None:
        st = self.state
        body = self._read_json()

        # ---- 计划任务 ----
        if path == "/api/scheduler/tasks":
            try:
                task = st.scheduler.create(body)
            except ValueError as exc:
                return self._error(400, str(exc))
            return self._json(201, {"ok": True, "task": task})
        m = re.match(r"^/api/scheduler/tasks/([^/]+)/(run|enable|disable)$", path)
        if m:
            tid, action = m.group(1), m.group(2)
            try:
                if action == "run":
                    st.scheduler.run_now(tid)
                    return self._json(200, {"ok": True, "task": st.scheduler.store.get(tid)})
                task = st.scheduler.set_enabled(tid, action == "enable")
                return self._json(200, {"ok": True, "task": task})
            except KeyError:
                return self._error(404, "计划任务不存在")
            except (ValueError, RuntimeError) as exc:
                return self._error(400, str(exc))

        # ---- 本地自动化 API ----
        if path == "/api/automation/start":
            try:
                status = st.automation.start()
            except AutomationError as exc:
                return self._json(409, {"ok": False, "error": exc.message, "code": exc.code, "status": st.automation.status()})
            return self._json(200, {"ok": True, "status": status, "accessToken": st.automation.access_token})
        if path == "/api/automation/stop":
            status = st.automation.stop(bool(body.get("emergency")))
            return self._json(200, {"ok": True, "status": status})
        if path == "/api/automation/call":
            if not self.headers.get("Authorization"):
                return self._error(401, "missing authorization")
            hdr = self.headers.get("Authorization")
            if not st.automation._authorized(hdr):
                return self._error(401, "invalid token")
            try:
                result = st.automation.call(body.get("method"), body.get("params") or {})
            except AutomationError as exc:
                return self._json(400, {"ok": False, "error": exc.message, "code": exc.code})
            except Exception as exc:  # noqa: BLE001
                return self._json(400, {"ok": False, "error": str(exc)})
            return self._json(200, {"ok": True, "result": result})

        # ---- MCP 权限 ----
        if path == "/api/mcp/permissions":
            pol = st.permissions.set_policy(
                enabled=body.get("enabled"),
                allow_profile_creation=body.get("allowProfileCreation"),
            )
            return self._json(200, {"ok": True, "policy": pol})
        m = re.match(r"^/api/mcp/profiles/([^/]+)$", path)
        if m:
            if not st.store.get(m.group(1)):
                return self._error(404, "profile not found")
            st.permissions.set_profile(m.group(1), bool(body.get("enabled")))
            return self._json(200, {"ok": True, "policy": st.permissions.get_policy()})
        if path == "/api/mcp/sessions/start":
            rec = st.mcp_sessions.start(
                name=str(body.get("name") or ""),
                profile_ids=body.get("profileIds") if isinstance(body.get("profileIds"), list) else None,
            )
            return self._json(201, {"ok": True, "session": rec})
        m = re.match(r"^/api/mcp/sessions/([^/]+)/stop$", path)
        if m:
            try:
                rec = st.mcp_sessions.stop(m.group(1))
            except KeyError:
                return self._error(404, "MCP 会话不存在")
            return self._json(200, {"ok": True, "session": rec})
        if path == "/api/ui-language":
            try:
                cfg = st.set_ui_settings({"language": body.get("language")})
            except ValueError as exc:
                return self._error(400, str(exc))
            return self._json(200, {"ok": True, "language": cfg["language"], "settings": cfg})

        # ---- 代理库 ----
        if path == "/api/proxies":
            try:
                item = st.proxies.add(body)
            except ValueError as exc:
                return self._error(400, str(exc))
            return self._json(201, {"ok": True, "proxy": item})
        if path == "/api/proxies/import":
            created = st.proxies.import_text(str(body.get("text") or ""))
            return self._json(200, {"ok": True, "created": created, "count": len(created)})
        m = re.match(r"^/api/proxies/([^/]+)/test$", path)
        if m:
            try:
                result = st.proxies.test(m.group(1))
            except KeyError:
                return self._error(404, "代理不存在")
            return self._json(200, {"ok": True, "result": result})

        # ---- 回收站 ----
        if path == "/api/trash/purge":
            days = body.get("retentionDays")
            n = st.store.purge_older_than(int(days)) if days else 0
            return self._json(200, {"ok": True, "purged": n})
        m = re.match(r"^/api/trash/([^/]+)/restore$", path)
        if m:
            try:
                prof = st.store.restore(m.group(1))
            except ValueError as exc:
                return self._error(400, str(exc))
            if not prof:
                return self._error(404, "回收站里没有该 profile")
            return self._json(200, {"ok": True, "profile": _profile_public(prof)})

        # ---- 备份 ----
        if path == "/api/backups":
            from . import backup as backup_mod
            try:
                out = backup_mod.export_backup(st.store, profile_ids=body.get("profileIds"))
            except Exception as exc:
                return self._error(400, str(exc))
            return self._json(200, {"ok": True, "path": str(out)})
        if path == "/api/backups/import":
            from . import backup as backup_mod
            try:
                created = backup_mod.import_backup(st.store, Path(str(body.get("path") or "")))
            except Exception as exc:
                return self._error(400, str(exc))
            return self._json(200, {"ok": True, "created": created})

        # ---- 存储 ----
        if path == "/api/storage/clear-cache":
            from . import storage as storage_mod
            res = storage_mod.clear_cache(st.store, body.get("profileId"))
            return self._json(200, {"ok": True, **res})

        # ---- 扩展 ----
        if path == "/api/extensions/import":
            try:
                item = st.extensions.import_dir(Path(str(body.get("path") or "")))
            except ValueError as exc:
                return self._error(400, str(exc))
            return self._json(201, {"ok": True, "extension": item})

        # ---- 窗口同步 ----
        m = re.match(r"^/api/window-sync/(tile|uniform-size|visit|same-tabs|close-tabs|bring-to-front|start|stop|dispatch-input)$", path)
        if m:
            ws_act = m.group(1)
            pids = body.get("profileIds") if isinstance(body.get("profileIds"), list) else None
            try:
                if ws_act == "tile":
                    return self._json(200, st.window_sync.tile(
                        profile_ids=pids, cols=body.get("cols"), gap=body.get("gap", 8)))
                if ws_act == "uniform-size":
                    return self._json(200, st.window_sync.uniform_size(
                        width=body.get("width", 1280), height=body.get("height", 800),
                        profile_ids=pids, cascade=bool(body.get("cascade", True)),
                        offset=body.get("offset", 36)))
                if ws_act == "visit":
                    return self._json(200, st.window_sync.visit(str(body.get("url") or ""), profile_ids=pids))
                if ws_act == "same-tabs":
                    slaves = body.get("slaveIds") if isinstance(body.get("slaveIds"), list) else pids
                    return self._json(200, st.window_sync.same_tabs(str(body.get("masterId") or ""), slave_ids=slaves))
                if ws_act == "close-tabs":
                    return self._json(200, st.window_sync.close_tabs(
                        profile_ids=pids, keep_first=bool(body.get("keepFirst", True))))
                if ws_act == "bring-to-front":
                    return self._json(200, st.window_sync.bring_to_front(profile_ids=pids))
                if ws_act == "dispatch-input":
                    return self._json(200, st.window_sync.dispatch_input(body.get("event") or {}, profile_ids=pids))
                if ws_act == "start":
                    slaves = body.get("slaveIds") if isinstance(body.get("slaveIds"), list) else pids
                    return self._json(200, {"ok": True, **st.window_sync.start(
                        str(body.get("masterId") or ""),
                        slave_ids=slaves,
                        sync_url=body.get("syncUrl", True) is not False,
                        sync_input=body.get("syncInput", True) is not False,
                    )})
                if ws_act == "stop":
                    return self._json(200, {"ok": True, **st.window_sync.stop()})
            except ValueError as exc:
                return self._error(400, str(exc))

        # ---- 内核管理 ----
        if path == "/api/kernels/select":
            target = str(body.get("id") or body.get("path") or "")
            try:
                return self._json(200, {"ok": True, **st.kernels.select(target, sessions=st.sessions)})
            except KeyError:
                return self._error(404, "内核不存在")
            except (ValueError, FileNotFoundError) as exc:
                return self._error(400, str(exc))
        if path == "/api/kernels/rollback":
            try:
                return self._json(200, {"ok": True, **st.kernels.rollback(sessions=st.sessions)})
            except (ValueError, FileNotFoundError) as exc:
                return self._error(400, str(exc))
        if path == "/api/kernels/verify":
            target = str(body.get("id") or body.get("path") or "")
            try:
                return self._json(200, {"ok": True, "result": st.kernels.verify(target, body.get("expectedSha256"))})
            except KeyError:
                return self._error(404, "内核不存在")
            except (ValueError, FileNotFoundError) as exc:
                return self._error(400, str(exc))
        if path == "/api/kernels/install":
            try:
                item = st.kernels.install(
                    str(body.get("path") or ""),
                    name=body.get("name"),
                    expected_sha256=body.get("expectedSha256"),
                )
            except (ValueError, FileNotFoundError) as exc:
                return self._error(400, str(exc))
            return self._json(201, {"ok": True, "kernel": item})

        # ---- 诊断 ----
        if path == "/api/diagnostics/cleanup-sessions":
            before = len(st.sessions._instances)
            st.sessions.cleanup_dead()
            after = len(st.sessions._instances)
            return self._json(200, {"ok": True, "cleaned": max(0, before - after), "remaining": after})

        # ---- profile 级：回收站 / cookies / 扩展 ----
        m = re.match(r"^/api/profiles/([^/]+)/trash$", path)
        if m:
            pid = m.group(1)
            st.sessions.close(pid)
            ok = st.store.trash(pid)
            return self._json(200 if ok else 404, {"ok": ok})
        m = re.match(r"^/api/profiles/([^/]+)/cookies$", path)
        if m:
            from . import cookies as cookies_mod
            pid = m.group(1)
            try:
                if isinstance(body.get("cookies"), list):
                    n = cookies_mod.import_cookies(st.sessions, pid, body["cookies"])
                elif body.get("path"):
                    n = cookies_mod.import_from_file(st.sessions, pid, Path(str(body["path"])))
                else:
                    return self._error(400, "需要 cookies 或 path")
            except Exception as exc:
                return self._error(400, str(exc))
            return self._json(200, {"ok": True, "imported": n})
        m = re.match(r"^/api/profiles/([^/]+)/extensions$", path)
        if m:
            prof = st.store.get(m.group(1))
            if not prof:
                return self._error(404, "profile not found")
            ids = body.get("extensionIds")
            if not isinstance(ids, list):
                return self._error(400, "extensionIds 必须是数组")
            prof.extension_ids = [str(x) for x in ids]
            st.store.save(prof)
            return self._json(200, {"ok": True, "profile": _profile_public(prof)})
        m = re.match(r"^/api/profiles/([^/]+)/apply-hardware-profile$", path)
        if m:
            from . import hardware_profiles
            prof = st.store.get(m.group(1))
            if not prof:
                return self._error(404, "profile not found")
            hw_id = str(body.get("hardwareProfileId") or "").strip()
            try:
                tpl = hardware_profiles.apply_to_fingerprint(prof.fingerprint, hw_id)
            except KeyError as exc:
                return self._error(404, str(exc))
            st.store.save(prof)
            return self._json(200, {"ok": True, "template": tpl, "profile": _profile_public(prof)})

        if path == "/api/profiles":
            name = str(body.get("name") or "新配置").strip() or "新配置"
            fp_data = body.get("fingerprint")
            fp = Fingerprint.from_dict(fp_data) if isinstance(fp_data, dict) else randomize.random_fingerprint(seed=None)
            prof = Profile(name=name, notes=str(body.get("notes") or ""), tags=[str(t) for t in (body.get("tags") or [])], fingerprint=fp)
            st.store.save(prof)
            return self._json(201, {"ok": True, "profile": _profile_public(prof)})

        if path == "/api/fingerprint/generate":
            base = body.get("fingerprint")
            fp = randomize.random_fingerprint(seed=None, base=base if isinstance(base, dict) else None)
            return self._json(200, {"ok": True, "fingerprint": fp.to_dict()})

        m = re.match(r"^/api/profiles/([^/]+)/(duplicate|launch|close|navigate|apply)$", path)
        if not m:
            return self._error(404, "not found")
        pid, action = m.group(1), m.group(2)

        if action == "duplicate":
            try:
                prof = st.store.duplicate(pid, body.get("name"))
            except KeyError:
                return self._error(404, "profile not found")
            return self._json(201, {"ok": True, "profile": _profile_public(prof)})

        if action == "launch":
            url = body.get("url") or None
            headless = body.get("headless")
            try:
                status = st.sessions.launch(pid, url=url, headless=headless)
            except KeyError:
                return self._error(404, "profile not found")
            except (LaunchError, FileNotFoundError) as exc:
                return self._error(400, str(exc))
            return self._json(200, {"ok": True, "status": status})

        if action == "close":
            return self._json(200, {"ok": True, **st.sessions.close(pid)})

        if action == "navigate":
            url = str(body.get("url") or "").strip()
            if not url:
                return self._error(400, "url required")
            if not re.match(r"^(https?|file|about|chrome|edge):", url):
                url = "https://" + url
            try:
                return self._json(200, {"ok": True, **st.sessions.navigate(pid, url)})
            except LaunchError as exc:
                return self._error(400, str(exc))

        if action == "apply":
            try:
                return self._json(200, {"ok": True, **st.sessions.apply_fingerprint(pid)})
            except LaunchError as exc:
                return self._error(400, str(exc))
        return self._error(404, "not found")

    # ---------- PUT ----------
    def _update_profile(self, pid: str) -> None:
        st = self.state
        prof = st.store.get(pid)
        if not prof:
            return self._error(404, "profile not found")
        body = self._read_json()
        if "name" in body:
            prof.name = str(body["name"]).strip() or prof.name
        if "notes" in body:
            prof.notes = str(body["notes"])
        if "tags" in body and isinstance(body["tags"], list):
            prof.tags = [str(t) for t in body["tags"]]
        if "extension_ids" in body and isinstance(body["extension_ids"], list):
            prof.extension_ids = [str(t) for t in body["extension_ids"]]
        if "fingerprint" in body and isinstance(body["fingerprint"], dict):
            try:
                prof.fingerprint = Fingerprint.from_dict(body["fingerprint"])
            except Exception as exc:
                return self._error(400, f"fingerprint 格式错误: {exc}")
        st.store.save(prof)
        return self._json(200, {"ok": True, "profile": _profile_public(prof)})

    # ---------- 静态 ----------
    def _static(self, path: str) -> None:
        if path in ("", "/"):
            path = "/index.html"
        rel = path.lstrip("/")
        if ".." in rel or rel.startswith("."):
            return self._error(403, "forbidden")
        target = (STATIC_DIR / rel).resolve()
        static_root = STATIC_DIR.resolve()
        if not target.is_relative_to(static_root):
            return self._error(403, "forbidden")
        if not target.is_file():
            return self._error(404, "not found")
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
        }.get(target.suffix, "application/octet-stream")
        return self._send(200, target.read_bytes(), ctype)


def create_server(
    store: ProfileStore,
    sessions: SessionManager,
    host: str = "127.0.0.1",
    port: int = 0,
    auth: AuthManager | None = None,
) -> ThreadingHTTPServer:
    eff_auth = auth if auth is not None else AuthManager.from_env_and_args(host=host)
    state = AppState(store, sessions, auth=eff_auth)
    state.ensure_seed_profiles()
    handler = type("BoundHandler", (Handler,), {"state": state})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    srv.app_state = state  # 供外部（测试 / CLI）拿到 scheduler、automation、auth 等
    return srv
