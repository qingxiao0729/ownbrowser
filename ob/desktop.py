"""WebView2 桌面壳：托管内置 HTTP 控制台 + 系统托盘常驻 + 原生文件/目录选择对话框 + 退出清理子进程。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__
from .paths import app_root, data_root, kernels_root, resource_root
from .server import create_server
from .session import SessionManager
from .store import ProfileStore


def _dialog_types():
    import webview

    fd = getattr(webview, "FileDialog", None)
    if fd is not None:
        return fd.OPEN, fd.FOLDER
    return getattr(webview, "OPEN_DIALOG", 10), getattr(webview, "FOLDER_DIALOG", 20)


def _open_folder_native(path: Path) -> bool:
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True
    except Exception:
        return False


def _load_tray_image():
    from PIL import Image, ImageDraw

    ico = resource_root() / "static" / "icon.ico"
    if not ico.is_file():
        ico = app_root() / "static" / "icon.ico"
    if ico.is_file():
        try:
            return Image.open(ico).convert("RGBA")
        except Exception:
            pass
    img = Image.new("RGBA", (64, 64), (79, 140, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse([16, 16, 48, 48], outline=(255, 255, 255, 255), width=5)
    return img


class DesktopApi:
    """暴露给前端 window.pywebview.api 的原生能力。"""

    def __init__(self, app_state=None) -> None:
        self._window = None
        self._app_state = app_state

    def attach(self, window) -> None:
        self._window = window

    def app_info(self) -> dict[str, Any]:
        return {
            "version": __version__,
            "frozen": bool(getattr(sys, "frozen", False)),
            "appRoot": str(app_root()),
            "resourceRoot": str(resource_root()),
            "dataRoot": str(data_root()),
            "kernelsRoot": str(kernels_root()),
        }

    def pick_folder(self, title: str = "选择目录") -> str:
        if self._window is None:
            return ""
        _open_t, folder_t = _dialog_types()
        res = self._window.create_file_dialog(folder_t, allow_multiple=False)
        if not res:
            return ""
        return str(res[0]) if isinstance(res, (list, tuple)) else str(res)

    def pick_file(self, title: str = "选择文件", kind: str = "zip") -> str:
        if self._window is None:
            return ""
        open_t, _folder_t = _dialog_types()
        file_types = ("ZIP 压缩包 (*.zip)", "所有文件 (*.*)") if kind == "zip" else ("所有文件 (*.*)",)
        res = self._window.create_file_dialog(open_t, allow_multiple=False, file_types=file_types)
        if not res:
            return ""
        return str(res[0]) if isinstance(res, (list, tuple)) else str(res)

    def open_data_dir(self) -> bool:
        return _open_folder_native(data_root())

    def get_desktop_prefs(self) -> dict[str, Any]:
        if self._app_state is None:
            return {"closeToTray": False}
        return self._app_state.get_ui_settings()

    def set_close_to_tray(self, enabled: bool) -> dict[str, Any]:
        if self._app_state is None:
            return {"closeToTray": bool(enabled)}
        return self._app_state.set_ui_settings({"closeToTray": bool(enabled)})


class TrayController:
    """系统托盘控制器（pystray，可选）。"""

    def __init__(self, window, srv, sm: SessionManager):
        self._window = window
        self._srv = srv
        self._sm = sm
        self._icon = None
        self.quitting = False

    def should_minimize_to_tray(self) -> bool:
        try:
            return bool(self._srv.app_state.get_ui_settings().get("closeToTray"))
        except Exception:
            return False

    def show_window(self, *_args) -> None:
        try:
            self._window.show()
            self._window.restore()
        except Exception:
            pass

    def hide_window(self, *_args) -> None:
        try:
            self._window.hide()
        except Exception:
            pass

    def open_data(self, *_args) -> None:
        _open_folder_native(data_root())

    def close_all_browsers(self, *_args) -> None:
        try:
            self._sm.close_all()
        except Exception:
            pass

    def toggle_close_to_tray(self, *_args) -> None:
        try:
            cur = self.should_minimize_to_tray()
            self._srv.app_state.set_ui_settings({"closeToTray": not cur})
        except Exception:
            pass

    def quit_app(self, *_args) -> None:
        self.quitting = True
        self.stop()
        try:
            self._window.destroy()
        except Exception:
            pass

    def start(self) -> None:
        if os.environ.get("OB_NO_TRAY") == "1":
            return
        try:
            import pystray

            menu = pystray.Menu(
                pystray.MenuItem("显示主窗口", self.show_window, default=True),
                pystray.MenuItem("隐藏到托盘", self.hide_window),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("打开数据目录", self.open_data),
                pystray.MenuItem("关闭所有浏览器环境", self.close_all_browsers),
                pystray.MenuItem(
                    "关闭窗口时最小化到托盘",
                    self.toggle_close_to_tray,
                    checked=lambda _item: self.should_minimize_to_tray(),
                ),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出 OwnBrowser", self.quit_app),
            )
            self._icon = pystray.Icon("OwnBrowser", _load_tray_image(), f"OwnBrowser v{__version__}", menu)
            threading.Thread(target=self._icon.run, name="ob-tray", daemon=True).start()
        except Exception:
            self._icon = None

    def stop(self) -> None:
        icon = self._icon
        self._icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass


def _smoke_check(base: str) -> dict[str, Any]:
    import webview  # noqa: F401

    report: dict[str, Any] = {
        "ok": True,
        "version": __version__,
        "frozen": bool(getattr(sys, "frozen", False)),
        "appRoot": str(app_root()),
        "resourceRoot": str(resource_root()),
        "dataRoot": str(data_root()),
        "kernelsRoot": str(kernels_root()),
        "webviewVersion": getattr(webview, "__version__", "unknown"),
        "endpoints": {},
    }
    for ep in ("/", "/api/health", "/api/kernels", "/api/window-sync/status", "/api/diagnostics",
               "/api/hardware-profiles", "/api/mcp/sessions", "/api/ui-language"):
        try:
            with urllib.request.urlopen(base + ep, timeout=15) as r:
                raw = r.read()
                if ep == "/":
                    ok = r.status == 200 and b"OwnBrowser" in raw
                    report["endpoints"][ep] = {"ok": ok, "status": r.status, "bytes": len(raw)}
                else:
                    data = json.loads(raw.decode("utf-8"))
                    ok = r.status == 200 and bool(data.get("ok"))
                    detail: dict[str, Any] = {"ok": ok, "status": r.status}
                    if ep == "/api/health":
                        detail["kernel"] = data.get("kernel")
                    if ep == "/api/kernels":
                        detail["kernelCount"] = len(data.get("kernels") or [])
                    if ep == "/api/diagnostics":
                        detail["overallStatus"] = data.get("overallStatus")
                    if ep == "/api/hardware-profiles":
                        detail["count"] = len(data.get("profiles") or [])
                    report["endpoints"][ep] = detail
                report["ok"] = report["ok"] and ok
        except Exception as exc:
            report["endpoints"][ep] = {"ok": False, "error": str(exc)}
            report["ok"] = False
    return report


def _launch_app_window_fallback(url: str, chrome_exe: str | None) -> int:
    """当 WebView2/pythonnet 不可用时，回退为独立应用窗口模式（--app=URL）。"""
    import shutil

    cands = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        chrome_exe or "",
        shutil.which("msedge") or "",
        shutil.which("chrome") or "",
    ]
    exe = next((c for c in cands if c and Path(c).is_file()), None)
    if not exe:
        raise RuntimeError("WebView2 启动失败，且未找到可用的 Edge/Chromium 浏览器用于回退")
    profile_dir = data_root() / "app-shell"
    profile_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([
        exe,
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        "--window-size=1380,880",
        "--no-first-run",
        "--no-default-browser-check",
    ])
    return proc.wait()


def run_desktop(
    host: str = "127.0.0.1",
    port: int = 0,
    chrome: str | None = None,
    smoke: bool = False,
) -> int:
    store = ProfileStore()
    sm = SessionManager(store, chrome_exe=chrome)
    srv = create_server(store, sm, host=host, port=port)
    bind_host, bind_port = srv.server_address[:2]
    base = f"http://{bind_host}:{bind_port}"
    th = threading.Thread(target=srv.serve_forever, name="ob-http-server", daemon=True)
    th.start()
    tray: TrayController | None = None

    try:
        if smoke:
            report = _smoke_check(base)
            text = json.dumps(report, ensure_ascii=False, indent=2)
            out_path = os.environ.get("OB_SMOKE_OUT")
            if out_path:
                p = Path(out_path)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")
            else:
                smoke_log = data_root() / "logs" / "desktop-smoke.json"
                smoke_log.parent.mkdir(parents=True, exist_ok=True)
                smoke_log.write_text(text, encoding="utf-8")
            if sys.stdout is not None:
                try:
                    print(text, flush=True)
                except Exception:
                    pass
            return 0 if report["ok"] else 1

        try:
            import webview

            api = DesktopApi(srv.app_state)
            window = webview.create_window(
                title=f"OwnBrowser · 指纹浏览器 v{__version__}",
                url=base + "/",
                js_api=api,
                width=1380,
                height=880,
                min_size=(960, 640),
                background_color="#0b0e14",
                text_select=True,
            )
            api.attach(window)
            tray = TrayController(window, srv, sm)

            def _on_closing():
                if tray and not tray.quitting and tray.should_minimize_to_tray():
                    tray.hide_window()
                    return False
                if tray:
                    tray.stop()
                return True

            window.events.closing += _on_closing
            tray.start()

            storage_dir = data_root() / "webview2"
            storage_dir.mkdir(parents=True, exist_ok=True)
            webview.start(
                gui="edgechromium",
                private_mode=False,
                storage_path=str(storage_dir),
            )
            return 0
        except Exception:
            import traceback

            if tray:
                tray.stop()
            fb_log = data_root() / "logs" / "desktop-webview-fallback.log"
            try:
                fb_log.parent.mkdir(parents=True, exist_ok=True)
                fb_log.write_text(traceback.format_exc(), encoding="utf-8")
            except Exception:
                pass
            return _launch_app_window_fallback(base + "/", sm.chrome_exe)
    finally:
        if tray:
            tray.stop()
        try:
            srv.app_state.shutdown()
        except Exception:
            pass
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
        try:
            sm.close_all()
        except Exception:
            pass
