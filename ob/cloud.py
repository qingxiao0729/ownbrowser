"""云端与 Linux 运行时辅助：显示模式（headless/Xvfb）、容器检测、回环地址判断与额外启动参数。"""

from __future__ import annotations

import ipaddress
import os
import shlex
import sys
from pathlib import Path
from typing import Any, Mapping

_HEADLESS_ON = {"1", "true", "yes", "on", "new", "headless", "always"}
_HEADLESS_OFF = {"0", "false", "no", "off", "headed", "window", "never"}


def is_loopback_host(host: str | None) -> bool:
    """判断监听地址是否仅限本机回环。"""
    h = str(host or "").strip().lower()
    if not h or h in ("localhost", "::1", "0:0:0:0:0:0:0:1"):
        return True
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def in_container(env: Mapping[str, str] | None = None) -> bool:
    """判断是否运行在 Docker / OCI 容器中。"""
    e = os.environ if env is None else env
    if str(e.get("OB_IN_CONTAINER") or "").strip().lower() in ("1", "true", "yes"):
        return True
    if e.get("container"):
        return True
    try:
        return Path("/.dockerenv").exists()
    except OSError:
        return False


def normalize_headless_value(value: Any) -> str:
    """将各种写法归一化为 'auto' | 'new' | 'off'。"""
    if isinstance(value, bool):
        return "new" if value else "off"
    s = str(value or "").strip().lower()
    if s in _HEADLESS_ON:
        return "new"
    if s in _HEADLESS_OFF:
        return "off"
    return "auto"


def resolve_headless_mode(
    fp_headless: Any = "auto",
    override: Any = None,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> tuple[bool, str]:
    """解析是否启用 --headless=new 以及判定原因。

    优先级：显式 override > profile.fingerprint.headless > OB_HEADLESS > 平台自动检测。
    """
    e = os.environ if env is None else env

    if override is not None:
        ov = normalize_headless_value(override)
        if ov == "new":
            return True, "override:headless=new"
        if ov == "off":
            return False, "override:headed"

    fp_mode = normalize_headless_value(fp_headless)
    if fp_mode == "new":
        return True, "profile:headless=new"
    if fp_mode == "off":
        return False, "profile:headed"

    env_raw = e.get("OB_HEADLESS")
    if env_raw is not None and str(env_raw).strip() != "":
        ev = normalize_headless_value(env_raw)
        if ev == "new":
            return True, "env:OB_HEADLESS"
        if ev == "off":
            return False, "env:OB_HEADLESS=off"

    plat = (platform_name or sys.platform).lower()
    has_display = bool(e.get("DISPLAY") or e.get("WAYLAND_DISPLAY") or e.get("OB_DISPLAY"))
    if plat.startswith("linux") and not has_display:
        return True, "auto:no-display"
    return False, "auto:display"


def parse_extra_chrome_args(env: Mapping[str, str] | None = None) -> list[str]:
    """从 OB_EXTRA_CHROME_ARGS 解析额外的 Chromium 启动参数。"""
    e = os.environ if env is None else env
    raw = str(e.get("OB_EXTRA_CHROME_ARGS") or "").strip()
    if not raw:
        return []
    try:
        return [tok for tok in shlex.split(raw) if tok]
    except ValueError:
        return [tok for tok in raw.split() if tok]


def display_status(
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> dict[str, Any]:
    """返回当前运行时显示环境状态（供 /api/health 与控制台使用）。"""
    e = os.environ if env is None else env
    plat = (platform_name or sys.platform).lower()
    is_hl, reason = resolve_headless_mode(fp_headless="auto", env=e, platform_name=plat)
    display = str(e.get("DISPLAY") or e.get("WAYLAND_DISPLAY") or e.get("OB_DISPLAY") or "")
    return {
        "platform": plat,
        "inContainer": in_container(e),
        "display": display,
        "headlessEnv": str(e.get("OB_HEADLESS") or ""),
        "effectiveDefaultMode": "headless" if is_hl else "headed",
        "reason": reason,
        "novncUrl": str(e.get("OB_NOVNC_URL") or "").strip(),
    }
