"""浏览器启动器：负责把 Profile 变成真实 Chromium 进程，并管 CDP 连接。"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from .cdp import Cdp
from . import cloud

# 常见 Chromium 系可执行文件候选（Windows 优先）
_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Chromium\Application\chrome.exe",
]


def find_chrome(explicit: str | None = None, prefer: str = "auto") -> str:
    from .kernel import find_kernel
    return find_kernel(prefer=prefer, explicit=explicit).path


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class BrowserInstance:
    def __init__(
        self,
        prof,
        chrome_exe: str,
        user_data_dir: Path,
        extra_args=None,
        headless: str | bool | None = None,
    ):
        self.profile = prof
        self.chrome_exe = chrome_exe
        self.user_data_dir = Path(user_data_dir)
        self.extra_args = list(extra_args or [])
        self.headless_override = headless
        self.is_headless = False
        self.headless_reason = ""
        self.port = _free_port()
        self.proc: subprocess.Popen | None = None
        self.cdp: Cdp | None = None
        self.bridge = None

    def _extension_paths(self) -> list[str]:
        """按 profile.extension_ids 解析扩展目录（<vault>/extensions/<id>）。"""
        ids = list(getattr(self.profile, "extension_ids", None) or [])
        if not ids:
            return []
        # user_data_dir = <vault>/profiles/<pid>/chrome-profile
        try:
            vault = self.user_data_dir.resolve().parents[2]
        except Exception:
            return []
        ext_root = vault / "extensions"
        out = []
        for eid in ids:
            d = ext_root / str(eid)
            if (d / "manifest.json").is_file():
                out.append(str(d))
        return out

    # ---- 端口与健康检查 ----
    def _wait_devtools(self, timeout: float = 30.0) -> None:
        deadline = time.time() + timeout
        url = f"http://127.0.0.1:{self.port}/json/version"
        while time.time() < deadline:
            if self.proc and self.proc.poll() is not None:
                raise RuntimeError(
                    f"Chromium 提前退出，exit={self.proc.returncode}，请检查参数"
                )
            try:
                with urllib.request.urlopen(url, timeout=1.5) as r:
                    json.load(r)
                    return
            except Exception:
                time.sleep(0.15)
        raise TimeoutError("等待 DevTools 端口超时")

    def _targets(self) -> list[dict[str, Any]]:
        url = f"http://127.0.0.1:{self.port}/json/list"
        with urllib.request.urlopen(url, timeout=3) as r:
            return json.load(r)

    def _pick_page_target(self, timeout: float = 20.0) -> str:
        deadline = time.time() + timeout
        last_err: Exception | None = None
        while time.time() < deadline:
            try:
                targets = self._targets()
                for t in targets:
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                        return t["webSocketDebuggerUrl"]
            except Exception as exc:
                last_err = exc
            time.sleep(0.2)
        raise RuntimeError(f"找不到可用的 page target：{last_err}")

    # ---- 启动 ----
    def build_args(self, platform_name: str | None = None) -> list[str]:
        from .kernel import describe_kernel, native_switches

        prof = self.profile
        fp = prof.fingerprint
        kernel = describe_kernel(self.chrome_exe)
        native = kernel.native and fp.kernel != "cdp"

        is_hl, hl_reason = cloud.resolve_headless_mode(
            getattr(fp, "headless", "auto"),
            override=self.headless_override,
            platform_name=platform_name,
        )
        self.is_headless = is_hl
        self.headless_reason = hl_reason

        self.user_data_dir.mkdir(parents=True, exist_ok=True)
        args = [
            self.chrome_exe,
            f"--remote-debugging-port={self.port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={self.user_data_dir}",
            "--no-sandbox",
            "--remote-allow-origins=*",
            f"--window-size={fp.window.width},{fp.window.height}",
            # 去掉“Chrome 正受到自动测试软件的控制”横幅
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-features=Translate,OptimizationHints,MediaRouter",
            "--disable-sync",
            "--metrics-recording-only",
            "--disable-component-update",
            "--password-store=basic",
            "--use-mock-keychain",
        ]
        if native:
            # 内核级指纹：由 fingerprint-chromium 原生解析这些开关
            args.extend(native_switches(fp, kernel, kernel_version=kernel.version or None))
        else:
            # 回退方案：CDP 注入模式（UA / 语言由启动参数 + Emulation 处理）
            if fp.user_agent:
                args.append(f"--user-agent={fp.user_agent}")
            if fp.locale:
                args.append(f"--lang={fp.locale}")
        # 代理
        proxy = fp.proxy
        if proxy.server:
            from urllib.parse import urlparse, quote

            server = proxy.server
            parsed = urlparse(server)
            user = proxy.username or parsed.username or ""
            pwd = proxy.password or parsed.password or ""
            bridged = False
            if (user or pwd) and server.lower().startswith(("http://", "https://", "socks5://", "socks5h://")):
                # Chrome 不支持带认证的 --proxy-server；统一由本地桥接替它完成 HTTP/SOCKS5 认证
                try:
                    from .proxybridge import ProxyBridge

                    host = parsed.hostname or ""
                    default_port = 1080 if server.lower().startswith("socks") else 8080
                    port = parsed.port or default_port
                    upstream = f"{parsed.scheme}://{quote(user)}:{quote(pwd)}@{host}:{port}"
                    if self.bridge is None:
                        self.bridge = ProxyBridge(upstream).start()
                    server = self.bridge.local_url
                    bridged = True
                except Exception:
                    pass
            args.append(f"--proxy-server={server}")
            if (user or pwd) and not bridged:
                args.append(f"--proxy-username={user}")
                args.append(f"--proxy-password={pwd}")
        # 扩展（每 profile 独立启用）
        try:
            ext_paths = self._extension_paths()
            if ext_paths:
                args.append("--load-extension=" + ",".join(ext_paths))
                args.append("--disable-extensions-except=" + ",".join(ext_paths))
        except Exception:
            pass
        # WebRTC 策略（内核级）
        if fp.webrtc_policy:
            args.append(f"--force-webrtc-ip-handling-policy={fp.webrtc_policy}")
        # 额外参数（来自指纹 / 全局配置 / 环境变量）
        env_extra = cloud.parse_extra_chrome_args()
        combined = args + list(fp.extra_args) + list(self.extra_args) + env_extra
        plat = (platform_name or sys.platform).lower()
        if plat.startswith("linux"):
            shm_setting = str(os.environ.get("OB_DISABLE_DEV_SHM_USAGE", "1")).strip().lower()
            if shm_setting not in ("0", "false", "no") and "--disable-dev-shm-usage" not in combined:
                args.append("--disable-dev-shm-usage")
            if "--disable-setuid-sandbox" not in combined:
                args.append("--disable-setuid-sandbox")
        if self.is_headless and not any(str(a).startswith("--headless") for a in combined):
            args.append("--headless=new")
        args.extend(fp.extra_args)
        args.extend(self.extra_args)
        args.extend(env_extra)
        if fp.start_url:
            args.append(fp.start_url)
        return args

    def launch(self, connect: bool = True, timeout: float = 30.0) -> "BrowserInstance":
        args = self.build_args()
        env = dict(os.environ)
        if not env.get("DISPLAY") and env.get("OB_DISPLAY"):
            env["DISPLAY"] = env["OB_DISPLAY"]
        popen_kwargs: dict[str, Any] = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "env": env,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True
        self.proc = subprocess.Popen(args, **popen_kwargs)
        self._wait_devtools(timeout)
        if connect:
            ws = self._pick_page_target()
            self.cdp = Cdp(ws)
        return self

    # ---- 关闭 ----
    def close(self, timeout: float = 8.0) -> None:
        if self.cdp:
            try:
                self.cdp.send("Browser.close", timeout=3)
            except Exception:
                pass
            self.cdp.close()
            self.cdp = None
        if self.proc:
            try:
                self.proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                if os.name != "nt":
                    try:
                        pgid = os.getpgid(self.proc.pid)
                        os.killpg(pgid, signal.SIGTERM)
                        try:
                            self.proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            os.killpg(pgid, signal.SIGKILL)
                    except Exception:
                        try:
                            self.proc.kill()
                        except Exception:
                            pass
                else:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
            self.proc = None
        if self.bridge is not None:
            try:
                self.bridge.stop()
            except Exception:
                pass
            self.bridge = None
