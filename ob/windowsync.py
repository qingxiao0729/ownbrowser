"""窗口同步管理：多开平铺、统一尺寸、置前、批量打开 URL、同步标签页与主从实时导航同步。"""

from __future__ import annotations

import ctypes
import json
import math
import os
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .session import SessionManager
from .store import ProfileStore


def _now_ms() -> int:
    return int(time.time() * 1000)


def _normalize_url(url: str) -> str:
    s = str(url or "").strip()
    if not s:
        return ""
    if not re.match(r"^(https?|file|about|chrome|edge|data):", s, re.IGNORECASE):
        s = "https://" + s
    return s


def work_area() -> dict[str, int]:
    """获取屏幕可用工作区（扣除任务栏），Linux 下支持 OB_SCREEN_SIZE 或 xdpyinfo，失败回退 1920x1040。"""
    if os.name == "nt":
        try:
            class _RECT(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            rect = _RECT()
            ok = ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
            if ok and rect.right > rect.left and rect.bottom > rect.top:
                return {
                    "left": int(rect.left),
                    "top": int(rect.top),
                    "width": int(rect.right - rect.left),
                    "height": int(rect.bottom - rect.top),
                }
        except Exception:
            pass
    else:
        env_size = str(os.environ.get("OB_SCREEN_SIZE") or "").strip().lower()
        m = re.match(r"^(\d+)x(\d+)$", env_size)
        if m:
            w, h = int(m.group(1)), int(m.group(2))
            if w > 0 and h > 0:
                return {"left": 0, "top": 0, "width": w, "height": h}
        try:
            import subprocess
            out = subprocess.run(
                ["xdpyinfo"], capture_output=True, text=True, timeout=2
            ).stdout
            m = re.search(r"dimensions:\s+(\d+)x(\d+)\s+pixels", out)
            if m:
                return {"left": 0, "top": 0, "width": int(m.group(1)), "height": int(m.group(2))}
        except Exception:
            pass
    return {"left": 0, "top": 0, "width": 1920, "height": 1040}


def _http_json(url: str, timeout: float = 2.5) -> Any:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


class WindowSyncManager:
    def __init__(self, store: ProfileStore, sessions: SessionManager):
        self.store = store
        self.sessions = sessions
        self._lock = threading.RLock()
        self._active = False
        self._master_id: str | None = None
        self._slave_ids: list[str] = []
        self._sync_url = True
        self._sync_input = True
        self._input_events = 0
        self._master_script_id: str | None = None
        self._master_cdp = None
        self._binding_cb = None
        self._started_at: int | None = None
        self._last_synced_url: str | None = None
        self._last_sync_at: int | None = None
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------- 内部 CDP 辅助 ----------
    def _targets_for(self, profile_ids: list[str] | None = None) -> list[str]:
        running = self.sessions.running_ids()
        if not profile_ids:
            return running
        wanted = {str(x) for x in profile_ids if x}
        return [pid for pid in running if pid in wanted]

    def _inst(self, pid: str):
        inst = self.sessions._instances.get(pid)
        if not inst or not self.sessions.is_running(pid):
            return None
        return inst

    def _get_window(self, inst) -> tuple[int, dict[str, Any]]:
        if not inst.cdp:
            raise RuntimeError("CDP 未连接")
        res = inst.cdp.send("Browser.getWindowForTarget", timeout=5.0)
        wid = int(res["windowId"])
        return wid, dict(res.get("bounds") or {})

    def _set_bounds(self, inst, left: int, top: int, width: int, height: int) -> dict[str, Any]:
        wid, _ = self._get_window(inst)
        # 最大化或最小化状态下直接改尺寸/坐标会报错，先切回 normal
        try:
            inst.cdp.send(
                "Browser.setWindowBounds",
                {"windowId": wid, "bounds": {"windowState": "normal"}},
                timeout=5.0,
            )
        except Exception:
            pass
        bounds = {
            "left": int(left),
            "top": int(top),
            "width": max(320, int(width)),
            "height": max(240, int(height)),
        }
        inst.cdp.send(
            "Browser.setWindowBounds",
            {"windowId": wid, "bounds": bounds},
            timeout=5.0,
        )
        return bounds

    def _page_targets(self, inst) -> list[dict[str, Any]]:
        try:
            targets = _http_json(f"http://127.0.0.1:{inst.port}/json/list", timeout=2.5)
        except Exception:
            return []
        out = []
        for t in targets or []:
            if t.get("type") != "page":
                continue
            url = str(t.get("url") or "")
            if url.startswith("devtools://"):
                continue
            out.append(t)
        return out

    def _close_target(self, inst, target_id: str) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{inst.port}/json/close/{target_id}", timeout=2.5) as r:
                r.read()
            return True
        except Exception:
            try:
                if inst.cdp:
                    inst.cdp.send("Target.closeTarget", {"targetId": target_id}, timeout=3.0)
                    return True
            except Exception:
                return False
        return False

    # ---------- 状态 ----------
    def status(self) -> dict[str, Any]:
        running = []
        for pid in self.sessions.running_ids():
            inst = self._inst(pid)
            if not inst:
                continue
            prof = self.store.get(pid)
            item: dict[str, Any] = {
                "id": pid,
                "name": prof.name if prof else pid,
                "pid": inst.proc.pid if inst.proc else None,
                "debugPort": inst.port,
                "bounds": None,
                "url": None,
            }
            if inst.cdp:
                try:
                    _, bounds = self._get_window(inst)
                    item["bounds"] = bounds
                except Exception:
                    pass
                try:
                    item["url"] = inst.cdp.evaluate("location.href", await_promise=False)
                except Exception:
                    pass
            running.append(item)
        with self._lock:
            return {
                "active": self._active,
                "masterId": self._master_id,
                "slaveIds": list(self._slave_ids),
                "syncUrl": self._sync_url,
                "syncInput": self._sync_input,
                "inputEvents": self._input_events,
                "startedAt": self._started_at,
                "lastSyncedUrl": self._last_synced_url,
                "lastSyncAt": self._last_sync_at,
                "screen": work_area(),
                "running": running,
            }

    # ---------- 批量窗口操作 ----------
    def tile(self, profile_ids: list[str] | None = None, cols: int | None = None, gap: int = 8) -> dict[str, Any]:
        targets = self._targets_for(profile_ids)
        if not targets:
            return {"ok": True, "count": 0, "items": []}
        area = work_area()
        n = len(targets)
        gap = max(0, int(gap))
        c = int(cols) if cols and int(cols) > 0 else math.ceil(math.sqrt(n))
        c = max(1, min(c, n))
        r = math.ceil(n / c)
        cell_w = max(320, (area["width"] - gap * (c + 1)) // c)
        cell_h = max(240, (area["height"] - gap * (r + 1)) // r)
        items: list[dict[str, Any]] = []
        for idx, pid in enumerate(targets):
            inst = self._inst(pid)
            if not inst:
                continue
            row, col = divmod(idx, c)
            left = area["left"] + gap + col * (cell_w + gap)
            top = area["top"] + gap + row * (cell_h + gap)
            try:
                bounds = self._set_bounds(inst, left, top, cell_w, cell_h)
                items.append({"id": pid, "ok": True, "bounds": bounds})
            except Exception as exc:
                items.append({"id": pid, "ok": False, "error": str(exc)})
        return {"ok": True, "count": sum(1 for x in items if x["ok"]), "cols": c, "rows": r, "items": items}

    def uniform_size(
        self,
        width: int = 1280,
        height: int = 800,
        profile_ids: list[str] | None = None,
        cascade: bool = True,
        offset: int = 36,
    ) -> dict[str, Any]:
        targets = self._targets_for(profile_ids)
        if not targets:
            return {"ok": True, "count": 0, "items": []}
        area = work_area()
        w = max(320, int(width))
        h = max(240, int(height))
        items: list[dict[str, Any]] = []
        for idx, pid in enumerate(targets):
            inst = self._inst(pid)
            if not inst:
                continue
            step = (idx * int(offset)) if cascade else 0
            left = area["left"] + 20 + (step % max(1, area["width"] - min(w, area["width"] // 2)))
            top = area["top"] + 20 + (step % max(1, area["height"] - min(h, area["height"] // 2)))
            try:
                bounds = self._set_bounds(inst, left, top, w, h)
                items.append({"id": pid, "ok": True, "bounds": bounds})
            except Exception as exc:
                items.append({"id": pid, "ok": False, "error": str(exc)})
        return {"ok": True, "count": sum(1 for x in items if x["ok"]), "items": items}

    def visit(self, url: str, profile_ids: list[str] | None = None) -> dict[str, Any]:
        norm = _normalize_url(url)
        if not norm:
            raise ValueError("url 不能为空")
        targets = self._targets_for(profile_ids)
        if not targets:
            return {"ok": True, "url": norm, "count": 0, "items": []}

        def _go(pid: str) -> dict[str, Any]:
            try:
                self.sessions.navigate(pid, norm)
                return {"id": pid, "ok": True, "url": norm}
            except Exception as exc:
                return {"id": pid, "ok": False, "error": str(exc)}

        with ThreadPoolExecutor(max_workers=min(8, len(targets))) as ex:
            items = list(ex.map(_go, targets))
        with self._lock:
            self._last_synced_url = norm
            self._last_sync_at = _now_ms()
        return {"ok": True, "url": norm, "count": sum(1 for x in items if x["ok"]), "items": items}

    def same_tabs(self, master_id: str, slave_ids: list[str] | None = None) -> dict[str, Any]:
        master = self._inst(str(master_id or ""))
        if not master:
            raise ValueError("主控环境未运行")
        pages = self._page_targets(master)
        urls = [str(t.get("url") or "") for t in pages if t.get("url")]
        if not urls:
            return {"ok": True, "masterId": master_id, "urls": [], "count": 0, "items": []}
        slaves = [pid for pid in self._targets_for(slave_ids) if pid != master_id]
        items: list[dict[str, Any]] = []
        for pid in slaves:
            inst = self._inst(pid)
            if not inst or not inst.cdp:
                items.append({"id": pid, "ok": False, "error": "未连接 CDP"})
                continue
            try:
                # 先把已有首标签页导航到第一条 URL，其余 URL 用 Target.createTarget 打开
                inst.cdp.send("Page.navigate", {"url": urls[0]}, timeout=10.0)
                opened = 1
                for u in urls[1:]:
                    try:
                        inst.cdp.send("Target.createTarget", {"url": u}, timeout=6.0)
                        opened += 1
                    except Exception:
                        pass
                items.append({"id": pid, "ok": True, "opened": opened})
            except Exception as exc:
                items.append({"id": pid, "ok": False, "error": str(exc)})
        with self._lock:
            self._last_synced_url = urls[0]
            self._last_sync_at = _now_ms()
        return {"ok": True, "masterId": master_id, "urls": urls, "count": sum(1 for x in items if x["ok"]), "items": items}

    def close_tabs(self, profile_ids: list[str] | None = None, keep_first: bool = True) -> dict[str, Any]:
        targets = self._targets_for(profile_ids)
        items: list[dict[str, Any]] = []
        total_closed = 0
        for pid in targets:
            inst = self._inst(pid)
            if not inst:
                continue
            pages = self._page_targets(inst)
            if keep_first and pages:
                attached_ws = getattr(inst.cdp, "ws_url", None) if inst.cdp else None
                keep_idx = None
                if attached_ws:
                    for i, t in enumerate(pages):
                        if t.get("webSocketDebuggerUrl") == attached_ws:
                            keep_idx = i
                            break
                if keep_idx is None:
                    # Chrome /json/list 通常按新→旧返回，保留最后一个（最早打开的）
                    keep_idx = len(pages) - 1
                to_close = [t for i, t in enumerate(pages) if i != keep_idx]
            else:
                to_close = pages
            closed = 0
            for t in to_close:
                tid = str(t.get("id") or "")
                if tid and self._close_target(inst, tid):
                    closed += 1
            total_closed += closed
            items.append({"id": pid, "ok": True, "closed": closed, "remaining": len(pages) - closed})
        return {"ok": True, "closed": total_closed, "items": items}

    def bring_to_front(self, profile_ids: list[str] | None = None) -> dict[str, Any]:
        targets = self._targets_for(profile_ids)
        items: list[dict[str, Any]] = []
        for pid in targets:
            inst = self._inst(pid)
            if not inst or not inst.cdp:
                continue
            try:
                wid, bounds = self._get_window(inst)
                if bounds.get("windowState") == "minimized":
                    inst.cdp.send(
                        "Browser.setWindowBounds",
                        {"windowId": wid, "bounds": {"windowState": "normal"}},
                        timeout=5.0,
                    )
                inst.cdp.send("Page.bringToFront", timeout=5.0)
                items.append({"id": pid, "ok": True})
            except Exception as exc:
                items.append({"id": pid, "ok": False, "error": str(exc)})
        return {"ok": True, "count": sum(1 for x in items if x["ok"]), "items": items}

    # ---------- 键鼠事件群控 ----------
    _INPUT_CAPTURE_JS = r"""
(() => {
  if (window.__obSyncInstalled) return;
  window.__obSyncInstalled = true;
  let active = true;
  const send = (obj) => {
    if (!active) return;
    try {
      if (typeof window.__obSyncInput === 'function') {
        window.__obSyncInput(JSON.stringify(obj));
      }
    } catch (e) {}
  };
  const modsOf = (e) => (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0);
  const btnOf = (b) => b === 1 ? 'middle' : (b === 2 ? 'right' : 'left');
  const normPos = (e) => ({
    rx: Math.max(0, Math.min(1, (e.clientX || 0) / Math.max(1, window.innerWidth || 1))),
    ry: Math.max(0, Math.min(1, (e.clientY || 0) / Math.max(1, window.innerHeight || 1))),
  });
  const onDown = (e) => {
    const p = normPos(e);
    send({ type: 'mousedown', button: btnOf(e.button), modifiers: modsOf(e), rx: p.rx, ry: p.ry });
  };
  const onUp = (e) => {
    const p = normPos(e);
    send({ type: 'mouseup', button: btnOf(e.button), modifiers: modsOf(e), rx: p.rx, ry: p.ry });
  };
  let wheelTimer = null, wdx = 0, wdy = 0, wrx = 0.5, wry = 0.5, wmod = 0;
  const onWheel = (e) => {
    const p = normPos(e);
    wdx += (e.deltaX || 0); wdy += (e.deltaY || 0);
    wrx = p.rx; wry = p.ry; wmod = modsOf(e);
    if (!wheelTimer) {
      wheelTimer = setTimeout(() => {
        send({ type: 'wheel', deltaX: wdx, deltaY: wdy, rx: wrx, ry: wry, modifiers: wmod });
        wdx = 0; wdy = 0; wheelTimer = null;
      }, 45);
    }
  };
  const onKeyDown = (e) => {
    if (e.isComposing) return;
    send({
      type: 'keydown', key: e.key || '', code: e.code || '',
      windowsVirtualKeyCode: e.keyCode || 0, modifiers: modsOf(e),
      text: (e.key && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) ? e.key : '',
    });
  };
  const onKeyUp = (e) => {
    if (e.isComposing) return;
    send({
      type: 'keyup', key: e.key || '', code: e.code || '',
      windowsVirtualKeyCode: e.keyCode || 0, modifiers: modsOf(e),
    });
  };
  const onCompEnd = (e) => {
    if (e.data) send({ type: 'text', text: String(e.data) });
  };
  window.addEventListener('mousedown', onDown, true);
  window.addEventListener('mouseup', onUp, true);
  window.addEventListener('wheel', onWheel, { capture: true, passive: true });
  window.addEventListener('keydown', onKeyDown, true);
  window.addEventListener('keyup', onKeyUp, true);
  window.addEventListener('compositionend', onCompEnd, true);
  window.__obSyncDisable = () => {
    active = false;
    window.removeEventListener('mousedown', onDown, true);
    window.removeEventListener('mouseup', onUp, true);
    window.removeEventListener('wheel', onWheel, true);
    window.removeEventListener('keydown', onKeyDown, true);
    window.removeEventListener('keyup', onKeyUp, true);
    window.removeEventListener('compositionend', onCompEnd, true);
    window.__obSyncInstalled = false;
  };
})();
"""

    def dispatch_input(self, event: dict[str, Any], profile_ids: list[str] | None = None) -> dict[str, Any]:
        """向目标运行中窗口广播单条鼠标/滚轮/键盘/文本事件。"""
        if not isinstance(event, dict):
            raise ValueError("event 必须是对象")
        etype = str(event.get("type") or "").lower()
        if etype not in ("mousedown", "mouseup", "wheel", "keydown", "keyup", "text"):
            raise ValueError(f"不支持的输入事件类型: {etype!r}")
        targets = self._targets_for(profile_ids)
        if not targets:
            return {"ok": True, "type": etype, "count": 0, "items": []}

        def _send_one(pid: str) -> dict[str, Any]:
            inst = self._inst(pid)
            if not inst or not inst.cdp:
                return {"id": pid, "ok": False, "error": "未连接 CDP"}
            try:
                if etype in ("mousedown", "mouseup", "wheel"):
                    dims = inst.cdp.evaluate(
                        "({w: window.innerWidth||1280, h: window.innerHeight||720})",
                        await_promise=False,
                    ) or {"w": 1280, "h": 720}
                    if "x" in event and "y" in event and "rx" not in event:
                        x = float(event.get("x") or 0)
                        y = float(event.get("y") or 0)
                    else:
                        rx = float(event.get("rx", 0.5))
                        ry = float(event.get("ry", 0.5))
                        x = round(max(0.0, min(1.0, rx)) * float(dims.get("w") or 1280), 1)
                        y = round(max(0.0, min(1.0, ry)) * float(dims.get("h") or 720), 1)
                    mods = int(event.get("modifiers") or 0)
                    if etype == "wheel":
                        inst.cdp.send("Input.dispatchMouseEvent", {
                            "type": "mouseWheel",
                            "x": x, "y": y,
                            "deltaX": float(event.get("deltaX") or 0),
                            "deltaY": float(event.get("deltaY") or 0),
                            "modifiers": mods,
                        }, timeout=5.0)
                    else:
                        btn = str(event.get("button") or "left")
                        if btn not in ("left", "right", "middle"):
                            btn = "left"
                        inst.cdp.send("Input.dispatchMouseEvent", {
                            "type": "mousePressed" if etype == "mousedown" else "mouseReleased",
                            "x": x, "y": y,
                            "button": btn,
                            "clickCount": int(event.get("clickCount") or 1),
                            "modifiers": mods,
                        }, timeout=5.0)
                elif etype in ("keydown", "keyup"):
                    params: dict[str, Any] = {
                        "type": "rawKeyDown" if etype == "keydown" else "keyUp",
                        "modifiers": int(event.get("modifiers") or 0),
                    }
                    if event.get("key"):
                        params["key"] = str(event["key"])
                    if event.get("code"):
                        params["code"] = str(event["code"])
                    vk = int(event.get("windowsVirtualKeyCode") or 0)
                    if vk:
                        params["windowsVirtualKeyCode"] = vk
                        params["nativeVirtualKeyCode"] = vk
                    txt = str(event.get("text") or "")
                    if etype == "keydown" and txt:
                        params["type"] = "keyDown"
                        params["text"] = txt
                    inst.cdp.send("Input.dispatchKeyEvent", params, timeout=5.0)
                elif etype == "text":
                    txt = str(event.get("text") or "")
                    if txt:
                        inst.cdp.send("Input.insertText", {"text": txt}, timeout=5.0)
                return {"id": pid, "ok": True}
            except Exception as exc:
                return {"id": pid, "ok": False, "error": str(exc)}

        with ThreadPoolExecutor(max_workers=min(8, len(targets))) as ex:
            items = list(ex.map(_send_one, targets))
        ok_n = sum(1 for x in items if x["ok"])
        with self._lock:
            self._input_events += ok_n
        return {"ok": True, "type": etype, "count": ok_n, "items": items}

    def _install_input_hook(self, master) -> None:
        if not master or not master.cdp:
            return
        cdp = master.cdp
        try:
            cdp.send("Runtime.enable", timeout=5.0)
            cdp.send("Page.enable", timeout=5.0)
            cdp.send("Runtime.addBinding", {"name": "__obSyncInput"}, timeout=5.0)
        except Exception:
            return

        def _on_binding(msg: dict[str, Any]) -> None:
            params = msg.get("params") or {}
            if params.get("name") != "__obSyncInput":
                return
            raw = params.get("payload")
            if not raw or not isinstance(raw, str):
                return
            try:
                ev = json.loads(raw)
            except Exception:
                return
            with self._lock:
                if not self._active or not self._sync_input:
                    return
                slaves = list(self._slave_ids)
            if slaves:
                self.dispatch_input(ev, profile_ids=slaves)

        self._master_cdp = cdp
        self._binding_cb = _on_binding
        cdp.on("Runtime.bindingCalled", _on_binding)
        try:
            res = cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": self._INPUT_CAPTURE_JS}, timeout=5.0)
            self._master_script_id = res.get("identifier")
        except Exception:
            self._master_script_id = None
        try:
            cdp.evaluate(self._INPUT_CAPTURE_JS, await_promise=False)
        except Exception:
            pass

    def _uninstall_input_hook(self) -> None:
        cdp = self._master_cdp
        cb = self._binding_cb
        sid = self._master_script_id
        self._master_cdp = None
        self._binding_cb = None
        self._master_script_id = None
        if cdp is None:
            return
        try:
            listeners = cdp._listeners.get("Runtime.bindingCalled")
            if listeners and cb in listeners:
                listeners.remove(cb)
        except Exception:
            pass
        if sid:
            try:
                cdp.send("Page.removeScriptToEvaluateOnNewDocument", {"identifier": sid}, timeout=3.0)
            except Exception:
                pass
        try:
            cdp.evaluate("window.__obSyncDisable && window.__obSyncDisable()", await_promise=False)
        except Exception:
            pass

    # ---------- 主从实时 URL + 键鼠同步 ----------
    def start(
        self,
        master_id: str,
        slave_ids: list[str] | None = None,
        sync_url: bool = True,
        sync_input: bool = True,
    ) -> dict[str, Any]:
        mid = str(master_id or "").strip()
        master = self._inst(mid)
        if not mid or not master:
            raise ValueError("主控环境未运行")
        slaves = [pid for pid in self._targets_for(slave_ids) if pid != mid]
        with self._lock:
            self._stop_locked()
            self._active = True
            self._master_id = mid
            self._slave_ids = slaves
            self._sync_url = bool(sync_url)
            self._sync_input = bool(sync_input)
            self._input_events = 0
            self._started_at = _now_ms()
            self._last_synced_url = None
            self._stop_evt.clear()
            if self._sync_input:
                self._install_input_hook(master)
            self._thread = threading.Thread(target=self._poll_loop, name="ob-window-sync", daemon=True)
            self._thread.start()
        return self.status()

    def _stop_locked(self) -> None:
        self._active = False
        self._stop_evt.set()
        th = self._thread
        self._thread = None
        if th and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=2.0)
        self._uninstall_input_hook()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_locked()
            self._master_id = None
            self._slave_ids = []
            self._started_at = None
        return self.status()

    def shutdown(self) -> None:
        self.stop()

    def _poll_loop(self) -> None:
        last_url: str | None = None
        with self._lock:
            mid = self._master_id
            sync_url = self._sync_url
            sync_input = self._sync_input
        if mid and sync_url:
            inst = self._inst(mid)
            if inst and inst.cdp:
                try:
                    last_url = inst.cdp.evaluate("location.href", await_promise=False)
                except Exception:
                    last_url = None
        last_url_check = time.time()
        interval = 0.05 if sync_input else 0.8
        while not self._stop_evt.wait(interval):
            with self._lock:
                if not self._active or not self._master_id:
                    return
                mid = self._master_id
                slaves = list(self._slave_ids)
                sync_url = self._sync_url
                sync_input = self._sync_input
            master = self._inst(mid)
            if not master or not master.cdp:
                with self._lock:
                    self._active = False
                return
            if sync_input:
                try:
                    master.cdp.drain_events(timeout=0.04)
                except Exception:
                    pass
            if sync_url and (time.time() - last_url_check >= 0.8):
                last_url_check = time.time()
                try:
                    cur_url = master.cdp.evaluate("location.href", await_promise=False)
                except Exception:
                    continue
                if cur_url and isinstance(cur_url, str) and cur_url != last_url and not cur_url.startswith("devtools://"):
                    last_url = cur_url
                    for pid in slaves:
                        if not self._inst(pid):
                            continue
                        try:
                            self.sessions.navigate(pid, cur_url)
                        except Exception:
                            pass
                    with self._lock:
                        self._last_synced_url = cur_url
                        self._last_sync_at = _now_ms()
