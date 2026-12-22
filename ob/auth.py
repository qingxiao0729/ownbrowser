"""控制台与 HTTP API 访问鉴权（Bearer / X-OB-Token / Basic Auth / HMAC HttpOnly Session Cookie）。

默认规则：
  - 监听回环地址（127.0.0.1 / localhost / ::1）且未配置 token/password → 关闭鉴权（保持本机零配置体验）。
  - 监听非回环地址（如 0.0.0.0）且未配置 token/password → 自动生成一次性随机访问令牌并启用鉴权
    （除非显式设置 --allow-insecure-no-auth / OB_ALLOW_INSECURE_NO_AUTH=1）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.cookies
import os
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Mapping

from . import cloud

_RATE_WINDOW_S = 300.0
_RATE_LIMIT = 10


def _env_bool(env: Mapping[str, str], key: str, default: bool = False) -> bool:
    raw = env.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class AuthConfig:
    enabled: bool = False
    token: str = ""
    username: str = "admin"
    password: str = ""
    auto_generated: bool = False
    session_ttl: int = 86400
    trust_proxy: bool = False
    cookie_name: str = "ob_session"


class AuthManager:
    def __init__(self, config: AuthConfig | None = None):
        self.config = config or AuthConfig()
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        seed = (
            f"ob-session-v1:{self.config.token}:"
            f"{self.config.username}:{self.config.password}"
        ).encode("utf-8")
        self._signing_key = hashlib.sha256(seed).digest()

    @classmethod
    def from_env_and_args(
        cls,
        host: str = "127.0.0.1",
        token: str | None = None,
        username: str | None = None,
        password: str | None = None,
        allow_insecure_no_auth: bool = False,
        env: Mapping[str, str] | None = None,
    ) -> "AuthManager":
        e = os.environ if env is None else env
        eff_token = str(token if token is not None else (e.get("OB_AUTH_TOKEN") or "")).strip()
        eff_user = str(username if username is not None else (e.get("OB_AUTH_USER") or "admin")).strip() or "admin"
        eff_password = str(password if password is not None else (e.get("OB_AUTH_PASSWORD") or "")).strip()
        allow_insecure = bool(allow_insecure_no_auth) or _env_bool(e, "OB_ALLOW_INSECURE_NO_AUTH", False)
        trust_proxy = _env_bool(e, "OB_TRUST_PROXY", False)
        try:
            ttl = max(300, int(e.get("OB_SESSION_TTL") or 86400))
        except (TypeError, ValueError):
            ttl = 86400

        auto_generated = False
        if eff_token or eff_password:
            enabled = True
        elif not cloud.is_loopback_host(host) and not allow_insecure:
            eff_token = secrets.token_urlsafe(24)
            enabled = True
            auto_generated = True
        else:
            enabled = False

        return cls(
            AuthConfig(
                enabled=enabled,
                token=eff_token,
                username=eff_user,
                password=eff_password,
                auto_generated=auto_generated,
                session_ttl=ttl,
                trust_proxy=trust_proxy,
            )
        )

    @property
    def enabled(self) -> bool:
        return bool(self.config.enabled)

    # ---------- 凭据校验 ----------
    def verify_credentials(
        self,
        token: str = "",
        username: str = "",
        password: str = "",
    ) -> bool:
        if not self.config.enabled:
            return True
        tok = str(token or "").strip()
        if self.config.token and tok and hmac.compare_digest(tok, self.config.token):
            return True
        if self.config.password and password:
            user_ok = hmac.compare_digest(str(username or "").strip(), self.config.username)
            pass_ok = hmac.compare_digest(str(password), self.config.password)
            if user_ok and pass_ok:
                return True
        return False

    # ---------- HMAC Session Token ----------
    def _sign(self, payload: str) -> str:
        return hmac.new(self._signing_key, payload.encode("ascii"), hashlib.sha256).hexdigest()

    def create_session_token(self, now: int | None = None) -> str:
        cur = int(time.time() if now is None else now)
        exp = cur + int(self.config.session_ttl)
        nonce = secrets.token_hex(12)
        payload = f"{exp}.{nonce}"
        return f"{payload}.{self._sign(payload)}"

    def verify_session_token(self, raw: str, now: int | None = None) -> bool:
        if not raw or not self.config.enabled:
            return False
        parts = str(raw).strip().split(".")
        if len(parts) != 3:
            return False
        exp_s, nonce, sig = parts
        if not exp_s.isdigit() or not nonce or not sig:
            return False
        cur = int(time.time() if now is None else now)
        if int(exp_s) < cur:
            return False
        expected = self._sign(f"{exp_s}.{nonce}")
        return hmac.compare_digest(sig, expected)

    def make_session_cookie(self, secure: bool = False) -> str:
        tok = self.create_session_token()
        parts = [
            f"{self.config.cookie_name}={tok}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={int(self.config.session_ttl)}",
        ]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)

    def clear_session_cookie(self, secure: bool = False) -> str:
        parts = [
            f"{self.config.cookie_name}=",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            "Max-Age=0",
        ]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)

    # ---------- 请求头鉴权 ----------
    def authenticate_headers(self, headers: Mapping[str, Any] | Any) -> tuple[bool, str]:
        if not self.config.enabled:
            return True, "disabled"

        # 1) X-OB-Token
        x_tok = str(headers.get("X-OB-Token") or "").strip()
        if x_tok and self.config.token and hmac.compare_digest(x_tok, self.config.token):
            return True, "x-ob-token"

        # 2) Authorization: Bearer / Basic
        auth_hdr = str(headers.get("Authorization") or "").strip()
        if auth_hdr:
            parts = auth_hdr.split(" ", 1)
            if len(parts) == 2:
                scheme, val = parts[0].lower(), parts[1].strip()
                if scheme == "bearer" and self.config.token and hmac.compare_digest(val, self.config.token):
                    return True, "bearer"
                if scheme == "basic" and self.config.password:
                    try:
                        decoded = base64.b64decode(val.encode("ascii")).decode("utf-8")
                        if ":" in decoded:
                            u, p = decoded.split(":", 1)
                            if self.verify_credentials(username=u, password=p):
                                return True, "basic"
                    except Exception:
                        pass

        # 3) Cookie
        raw_cookie = str(headers.get("Cookie") or "").strip()
        if raw_cookie:
            jar = http.cookies.SimpleCookie()
            try:
                jar.load(raw_cookie)
                morsel = jar.get(self.config.cookie_name)
                if morsel and self.verify_session_token(morsel.value):
                    return True, "cookie"
            except Exception:
                pass

        return False, ""

    # ---------- 失败限流 ----------
    def client_ip(self, remote_addr: str | None, headers: Mapping[str, Any] | Any) -> str:
        if self.config.trust_proxy:
            xff = str(headers.get("X-Forwarded-For") or "").strip()
            if xff:
                first = xff.split(",", 1)[0].strip()
                if first:
                    return first
            real_ip = str(headers.get("X-Real-IP") or "").strip()
            if real_ip:
                return real_ip
        return str(remote_addr or "unknown")

    def _prune(self, ip: str, now: float) -> list[float]:
        cutoff = now - _RATE_WINDOW_S
        hist = [t for t in self._failures.get(ip, []) if t >= cutoff]
        if hist:
            self._failures[ip] = hist
        else:
            self._failures.pop(ip, None)
        return hist

    def is_rate_limited(self, ip: str, now: float | None = None) -> bool:
        t = time.time() if now is None else now
        with self._lock:
            return len(self._prune(ip, t)) >= _RATE_LIMIT

    def record_failure(self, ip: str, now: float | None = None) -> None:
        t = time.time() if now is None else now
        with self._lock:
            hist = self._prune(ip, t)
            hist.append(t)
            self._failures[ip] = hist

    def clear_failures(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)

    # ---------- 状态摘要 ----------
    def public_status(self, authenticated: bool) -> dict[str, Any]:
        return {
            "enabled": self.config.enabled,
            "authenticated": bool(authenticated),
            "hasToken": bool(self.config.token),
            "hasPassword": bool(self.config.password),
            "usernameHint": self.config.username if self.config.password else "",
        }
