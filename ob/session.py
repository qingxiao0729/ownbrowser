"""会话管理：启动 / 关闭 profile 对应的 Chromium，应用指纹，记录运行状态。"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

from . import inject
from .kernel import KernelInfo, describe_kernel, find_kernel
from .launcher import BrowserInstance
from .models import Profile
from .store import ProfileStore


class LaunchError(Exception):
    pass


def _kernel_native(fp, exe: str) -> bool:
    return describe_kernel(exe).native and fp.kernel != "cdp"


class SessionManager:
    def __init__(self, store: ProfileStore, chrome_exe: str | None = None, kernel_prefer: str = "auto"):
        self.store = store
        self.kernel_prefer = kernel_prefer
        explicit = chrome_exe
        if not explicit and not os.environ.get("OB_CHROME"):
            cfg_path = self.store.vault / "kernel-config.json"
            if cfg_path.is_file():
                try:
                    active = json.loads(cfg_path.read_text(encoding="utf-8")).get("activePath")
                    if active and os.path.isfile(str(active)):
                        explicit = str(active)
                except Exception:
                    pass
        self.kernel = find_kernel(prefer=kernel_prefer, explicit=explicit)
        self.chrome_exe = self.kernel.path
        self._lock = threading.RLock()
        self._instances: dict[str, BrowserInstance] = {}
        self._meta: dict[str, dict[str, Any]] = {}

    def set_kernel(self, exe_path: str) -> KernelInfo:
        """热切换后续启动使用的浏览器内核。"""
        with self._lock:
            if not exe_path or not os.path.isfile(exe_path):
                raise FileNotFoundError(f"内核不存在: {exe_path}")
            info = describe_kernel(exe_path)
            self.kernel = info
            self.chrome_exe = info.path
            return info

    # ---------- 查询 ----------
    def is_running(self, pid: str) -> bool:
        inst = self._instances.get(pid)
        return bool(inst and inst.proc and inst.proc.poll() is None)

    def running_ids(self) -> list[str]:
        return [pid for pid in list(self._instances) if self.is_running(pid)]

    def status(self, pid: str) -> dict[str, Any]:
        inst = self._instances.get(pid)
        if not inst:
            return {"running": False}
        alive = self.is_running(pid)
        return {
            "running": alive,
            "pid": inst.proc.pid if inst.proc else None,
            "debug_port": inst.port,
            "user_data_dir": str(inst.user_data_dir),
            "kernel": getattr(self.kernel, "get", lambda k, d=None: d)("engine", "system-chromium"),
            "kernel_version": self.kernel.version,
            "native": self.kernel.native,
            "headless": bool(self._meta.get(pid, {}).get("headless", False)),
            "headless_reason": self._meta.get(pid, {}).get("headless_reason", ""),
            "emulation": self._meta.get(pid, {}).get("emulation"),
            "inject_id": self._meta.get(pid, {}).get("inject_id"),
        }

    # ---------- 启动 ----------
    def launch(
        self,
        pid: str,
        url: str | None = None,
        connect: bool = True,
        headless: str | bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            prof = self.store.get(pid)
            if not prof:
                raise LaunchError(f"profile 不存在: {pid}")
            if self.is_running(pid):
                # 已运行：如果指定了 URL，直接导航
                if url and self._instances[pid].cdp:
                    self.navigate(pid, url)
                return self.status(pid)

            fp = prof.fingerprint
            if url:
                fp.start_url = url
            elif not fp.start_url:
                fp.start_url = "about:blank"

            # 网络身份跟代理出口走：查不到就退回手填值，不阻塞启动
            geo_identity = None
            if (getattr(fp, "network_identity_mode", "manual") == "proxy"
                    and getattr(fp.proxy, "server", "")):
                try:
                    from . import geoip

                    geo_identity = geoip.resolve(fp.proxy.server, fp.proxy.username, fp.proxy.password)
                    geoip.apply_to_fingerprint(fp, geo_identity)
                except Exception:
                    geo_identity = None

            user_data_dir = self.store.chrome_profile_dir(pid)
            inst = BrowserInstance(prof, self.chrome_exe, user_data_dir, headless=headless)
            inst.launch(connect=connect)
            self._instances[pid] = inst

            emu_stats = {}
            inject_id = None
            native = _kernel_native(fp, self.chrome_exe)
            if connect and inst.cdp:
                inst.cdp.send("Page.enable")
                inst.cdp.send("Runtime.enable")
                # 内核级模式：UA / 语言 / 时区 / 硬件 / canvas / webgl / audio 由内核原生处理；
                # 只有内核不生效的两项（screen 尺寸、devicePixelRatio）继续走 CDP Emulation。
                # 仍需 CDP 把 screen / dpr 设成画像值，否则会暴露宿主真实屏幕。
                if native:
                    emu_stats = inject.apply_emulation(
                        inst.cdp, fp, native=True,
                        only={"metrics", "timezone", "locale"},
                    )
                    # 原生模式不再装 JS 注入（避免 toString 可识别）
                    inject_id = None
                else:
                    emu_stats = inject.apply_emulation(inst.cdp, fp)
                    inject_id = inject.install_js(inst.cdp, fp)
                # 新文档已经装过脚本后的首次导航才生效，强制 reload 一次
                try:
                    if fp.start_url and fp.start_url != "about:blank":
                        self._goto(inst, fp.start_url)
                except Exception:
                    pass
            self._meta[pid] = {
                "emulation": emu_stats,
                "inject_id": inject_id,
                "native": native,
                "headless": inst.is_headless,
                "headless_reason": inst.headless_reason,
                "geo_identity": geo_identity,
            }

            prof.fingerprint = fp
            prof.last_launched_at = int(time.time() * 1000)
            self.store.save(prof)
            return self.status(pid)

    # ---------- 导航 ----------
    def _goto(self, inst: BrowserInstance, url: str, timeout: float = 30.0) -> None:
        cdp = inst.cdp
        if not cdp:
            raise LaunchError("CDP 未连接")
        cdp.send("Page.navigate", {"url": url}, timeout=timeout)
        deadline = time.time() + timeout
        while time.time() < deadline:
            state = cdp.evaluate("document.readyState", await_promise=False)
            if state in ("complete", "interactive"):
                return
            time.sleep(0.1)

    def navigate(self, pid: str, url: str) -> dict[str, Any]:
        inst = self._instances.get(pid)
        if not inst or not self.is_running(pid):
            raise LaunchError("profile 未运行")
        self._goto(inst, url)
        return {"ok": True, "url": url}

    # ---------- 指纹操作 ----------
    def font_audit(self, pid: str) -> dict[str, Any]:
        from . import hardware_profiles

        inst = self._instances.get(pid)
        if not inst or not inst.cdp or not self.is_running(pid):
            raise LaunchError("profile 未运行")
        prof = self.store.get(pid)
        claimed_os = (
            (prof.fingerprint.fingerprint_platform or prof.fingerprint.ua_platform)
            if prof else "windows"
        )
        js = inject.build_font_audit_js(hardware_profiles.ALL_PROBE_FONTS)
        detected = inst.cdp.evaluate(js, await_promise=False) or []
        return hardware_profiles.audit_fonts(detected, claimed_os)

    def probe(self, pid: str) -> dict[str, Any]:
        inst = self._instances.get(pid)
        if not inst or not inst.cdp or not self.is_running(pid):
            raise LaunchError("profile 未运行")
        data = inst.cdp.evaluate(inject.FINGERPRINT_PROBE_JS)
        prof = self.store.get(pid)
        if prof and getattr(prof.fingerprint, "font_audit_enabled", False):
            try:
                data["fontAudit"] = self.font_audit(pid)
            except Exception as exc:
                data["fontAuditError"] = str(exc)
        return data

    def apply_fingerprint(self, pid: str) -> dict[str, Any]:
        """把 profile 里当前的指纹重新应用到运行中的实例（会 reload 页面）。"""
        inst = self._instances.get(pid)
        prof = self.store.get(pid)
        if not prof:
            raise LaunchError(f"profile 不存在: {pid}")
        if not inst or not inst.cdp or not self.is_running(pid):
            return {"applied": False, "reason": "not running"}
        inst.cdp.send("Page.enable")
        native = _kernel_native(prof.fingerprint, self.chrome_exe)
        if native:
            stats = inject.apply_emulation(inst.cdp, prof.fingerprint, native=True,
                                            only={"metrics", "timezone", "locale"})
            return {
                "applied": False,
                "native": True,
                "reason": "内核级模式：UA/硬件/Canvas 等由 --fingerprint-* 在启动时确定，需重启生效；仅 screen/dpr 已热应用",
                "emulation": stats,
            }
        stats = inject.apply_emulation(inst.cdp, prof.fingerprint)
        new_id = inject.install_js(inst.cdp, prof.fingerprint)
        old_id = self._meta.get(pid, {}).get("inject_id")
        if old_id and old_id != new_id:
            try:
                inst.cdp.send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": old_id})
            except Exception:
                pass
        self._meta.setdefault(pid, {})["inject_id"] = new_id
        self._meta[pid]["emulation"] = stats
        # reload 让新脚本生效
        try:
            url = inst.cdp.evaluate("location.href", await_promise=False)
            if url and url.startswith("http"):
                self._goto(inst, url)
            else:
                inst.cdp.send("Page.reload", {"ignoreCache": True})
        except Exception:
            pass
        return {"applied": True, "emulation": stats, "inject_id": new_id}

    # ---------- 关闭 ----------
    def close(self, pid: str, timeout: float = 8.0) -> dict[str, Any]:
        with self._lock:
            inst = self._instances.pop(pid, None)
            self._meta.pop(pid, None)
            if not inst:
                return {"closed": False, "reason": "not running"}
            inst.close(timeout=timeout)
            return {"closed": True}

    def close_all(self) -> None:
        for pid in list(self._instances):
            try:
                self.close(pid)
            except Exception:
                pass

    def cleanup_dead(self) -> None:
        for pid in list(self._instances):
            if not self.is_running(pid):
                self._instances.pop(pid, None)
                self._meta.pop(pid, None)
