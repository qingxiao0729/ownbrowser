"""页面控制层：给自动化 API / MCP 用的页面操作原语。

设计：
  - 每个 profile 一个 Chromium 实例（一个 page target），页面元素用「引用」寻址：
    执行 JS 遍历可交互元素，把元素存进 window.__obRefs（ref -> element），
    snapshot 返回 [{ref, role, name, tag, attrs}]。
  - 所有操作走 CDP（Runtime.evaluate / Page.captureScreenshot / Page.navigate）。
"""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import urlparse

SNAPSHOT_JS = r"""
(() => {
  const maxNodes = 400;
  const out = [];
  const refs = (window.__obRefs = window.__obRefs || {});
  let n = 0;
  const isVisible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const s = getComputedStyle(el);
    return s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
  };
  const selector = 'a,button,input,textarea,select,[role],[onclick],[contenteditable="true"],h1,h2,h3,label,img';
  const nodes = document.querySelectorAll(selector);
  for (const el of nodes) {
    if (n >= maxNodes) break;
    if (!isVisible(el)) continue;
    const role = el.getAttribute('role') || ({
      A: 'link', BUTTON: 'button', INPUT: el.type === 'checkbox' ? 'checkbox' : 'textbox',
      TEXTAREA: 'textbox', SELECT: 'combobox', H1: 'heading', H2: 'heading',
      H3: 'heading', LABEL: 'label', IMG: 'img'
    }[el.tagName] || 'generic');
    const name = (el.getAttribute('aria-label') || el.getAttribute('alt') || el.getAttribute('title')
      || el.getAttribute('placeholder') || (el.innerText || el.value || '').trim().slice(0, 120));
    const ref = 'e' + (++n);
    refs[ref] = el;
    const rect = el.getBoundingClientRect();
    out.push({ ref, role, name, tag: el.tagName.toLowerCase(), value: el.value ?? null,
               href: el.getAttribute('href') || null, checked: el.checked ?? null,
               rect: { x: Math.round(rect.x), y: Math.round(rect.y), w: Math.round(rect.width), h: Math.round(rect.height) } });
  }
  return { url: location.href, title: document.title, nodes: out, total: nodes.length };
})()
"""


class PageError(Exception):
    pass


class PageController:
    """绑定到一个运行中的 BrowserInstance。"""

    def __init__(self, sessions, profile_id: str):
        self.sessions = sessions
        self.profile_id = profile_id

    # ---------- 基础 ----------
    def _inst(self):
        inst = self.sessions._instances.get(self.profile_id)
        if not inst or not inst.cdp:
            raise PageError("环境未启动")
        return inst

    def _eval(self, expr: str):
        inst = self._inst()
        return inst.cdp.evaluate(expr, await_promise=False)

    # ---------- 导航 ----------
    def navigate(self, url: str) -> dict[str, Any]:
        if not isinstance(url, str) or not url.strip():
            raise PageError("网页地址无效")
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https", "file", "about", "data"):
            raise PageError("只允许导航到 http/https 网页")
        info = self.sessions.navigate(self.profile_id, url)
        return {"url": url, "title": self._safe("document.title"), **info}

    def _safe(self, expr: str) -> Any:
        try:
            return self._eval(expr)
        except Exception:
            return None

    def open(self, url: str) -> dict[str, Any]:
        return self.navigate(url)

    def reload(self, ignore_cache: bool = False) -> dict[str, Any]:
        inst = self._inst()
        inst.cdp.send("Page.reload", {"ignoreCache": bool(ignore_cache)})
        return {"ok": True, "url": self._safe("location.href")}

    def history(self, direction: str) -> dict[str, Any]:
        inst = self._inst()
        expr = (
            "history.back(), location.href"
            if direction == "back"
            else "history.forward(), location.href"
        )
        return {"url": self._eval(expr)}

    # ---------- 快照 / 读取 ----------
    def snapshot(self, cursor: str | None = None, page_size: int = 200, previous=None, compact: bool = False):
        inst = self._inst()
        data = inst.cdp.evaluate(SNAPSHOT_JS, await_promise=False)
        nodes = data.get("nodes", [])
        start = 0
        if cursor:
            try:
                start = max(0, int(cursor))
            except Exception:
                raise PageError("页面快照游标无效")
        size = max(1, min(int(page_size or 200), 400))
        page = nodes[start:start + size]
        nxt = str(start + size) if start + size < len(nodes) else None
        return {
            "url": data.get("url"),
            "title": data.get("title"),
            "total": data.get("total"),
            "cursor": cursor,
            "nextCursor": nxt,
            "nodes": page,
        }

    def screenshot(self, full_page: bool = False) -> dict[str, Any]:
        inst = self._inst()
        params: dict[str, Any] = {"format": "png"}
        if full_page:
            try:
                metrics = inst.cdp.send("Page.getLayoutMetrics")
                content = metrics.get("cssContentSize") or metrics.get("contentSize")
                if content:
                    inst.cdp.send(
                        "Emulation.setDeviceMetricsOverride",
                        {
                            "width": int(content["width"]),
                            "height": int(content["height"]),
                            "deviceScaleFactor": 0,
                            "mobile": False,
                        },
                    )
            except Exception:
                pass
        r = inst.cdp.send("Page.captureScreenshot", params, timeout=30)
        if full_page:
            try:
                inst.cdp.send("Emulation.clearDeviceMetricsOverride")
            except Exception:
                pass
        if "data" not in r:
            raise PageError("截图失败")
        return {"format": "png", "data": r["data"], "bytes": len(r["data"]) * 3 // 4}

    # ---------- 元素操作 ----------
    def _ensure_refs(self) -> None:
        self._inst().cdp.evaluate(SNAPSHOT_JS, await_promise=False)

    def _ref_expr(self, ref: str) -> str:
        if not isinstance(ref, str) or not ref.startswith("e"):
            raise PageError("页面元素引用无效")
        return f"(window.__obRefs && window.__obRefs[{json.dumps(ref)}])"

    def _with_ref(self, ref: str, js_fn_body: str):
        return self._eval(
            f"(() => {{ const el = {self._ref_expr(ref)}; if (!el) throw new Error('元素引用已失效，请重新读取页面'); {js_fn_body} }})()"
        )

    def click(self, ref: str) -> dict[str, Any]:
        self._with_ref(
            ref,
            "el.scrollIntoView({block:'center'}); el.click(); return true;",
        )
        return {"ok": True, "ref": ref}

    def type_text(self, ref: str, text: str, clear: bool = True) -> dict[str, Any]:
        if not isinstance(text, str):
            raise PageError("页面输入参数无效")
        self._with_ref(
            ref,
            """
            el.focus();
            if (el.isContentEditable) { el.innerText = %s; }
            else {
              const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
              const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
              setter ? setter.call(el, %s) : (el.value = %s);
            }
            el.dispatchEvent(new Event('input', {bubbles:true}));
            el.dispatchEvent(new Event('change', {bubbles:true}));
            return true;
            """
            % (json.dumps(text), json.dumps(text), json.dumps(text)),
        )
        return {"ok": True, "ref": ref, "text": text}

    def set_checked(self, ref: str, checked: bool) -> dict[str, Any]:
        self._with_ref(
            ref,
            "if (el.checked !== %s) el.click(); return el.checked;"
            % ("true" if checked else "false"),
        )
        return {"ok": True, "ref": ref, "checked": checked}

    def select_options(self, ref: str, values: list[str]) -> dict[str, Any]:
        self._with_ref(
            ref,
            "for (const o of el.options) o.selected = %s.includes(o.value);"
            " el.dispatchEvent(new Event('change', {bubbles:true})); return [...el.selectedOptions].map(o=>o.value);"
            % json.dumps(list(values)),
        )
        return {"ok": True, "ref": ref, "values": values}

    def hover(self, ref: str) -> dict[str, Any]:
        self._with_ref(
            ref,
            "el.dispatchEvent(new MouseEvent('mouseover', {bubbles:true}));"
            " el.dispatchEvent(new MouseEvent('mouseenter', {bubbles:true})); return true;",
        )
        return {"ok": True, "ref": ref}

    def text_of(self, ref: str) -> dict[str, Any]:
        val = self._with_ref(
            ref,
            "return (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();",
        )
        s = str(val or "")
        return {"ref": ref, "text": s, "length": len(s)}

    def attribute(self, ref: str, name: str) -> dict[str, Any]:
        if not isinstance(name, str) or not name:
            raise PageError("页面属性读取参数无效")
        val = self._with_ref(ref, f"return el.getAttribute({json.dumps(name)});")
        return {"ref": ref, "name": name, "value": val}

    # ---------- 页面级查询 ----------
    def find(self, query: str, max_results: int = 50) -> dict[str, Any]:
        if not isinstance(query, str) or not query:
            raise PageError("页面查找文本无效")
        res = self._eval(
            """
            (() => {
              const q = %s.toLowerCase();
              const hits = [];
              const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
              let node;
              while ((node = walker.nextNode()) && hits.length < %d) {
                const t = (node.nodeValue || '').trim();
                if (!t || !t.toLowerCase().includes(q)) continue;
                const el = node.parentElement;
                hits.push({ tag: el.tagName.toLowerCase(), text: t.slice(0, 200),
                            class: el.className && String(el.className).slice(0, 80) });
              }
              return hits;
            })()
            """
            % (json.dumps(query), max(1, min(int(max_results or 50), 200)))
        )
        return {"query": query, "results": res or []}

    def markdown(self, max_chars: int = 8000) -> dict[str, Any]:
        md = self._eval(
            """
            (() => {
              const parts = [];
              const pick = document.querySelector('article, main, [role=main], body');
              const nodes = pick ? pick.querySelectorAll('h1,h2,h3,h4,p,li,pre,code,blockquote,a,img,table') : [];
              for (const el of nodes) {
                if (parts.join('\\n').length > %d) break;
                const tag = el.tagName.toLowerCase();
                const txt = (el.innerText || '').trim();
                if (tag === 'h1') parts.push('# ' + txt);
                else if (tag === 'h2') parts.push('## ' + txt);
                else if (tag === 'h3') parts.push('### ' + txt);
                else if (tag === 'h4') parts.push('#### ' + txt);
                else if (tag === 'p') parts.push(txt);
                else if (tag === 'li') parts.push('- ' + txt);
                else if (tag === 'pre') parts.push('```\\n' + txt + '\\n```');
                else if (tag === 'blockquote') parts.push('> ' + txt);
                else if (tag === 'a' && el.getAttribute('href')) parts.push('[' + txt + '](' + el.href + ')');
                else if (tag === 'img' && el.getAttribute('src')) parts.push('![' + (el.alt||'') + '](' + el.src + ')');
              }
              return parts.join('\\n').slice(0, %d);
            })()
            """
            % (max_chars, max_chars)
        )
        s = str(md or "")
        return {"markdown": s, "length": len(s), "truncated": len(s) >= max_chars}

    def table(self, ref: str | None = None, index: int = 0, max_rows: int = 100, max_columns: int = 20):
        expr = "document.querySelectorAll('table')[%d]" % (0 if not ref else 0)
        if ref:
            base = self._ref_expr(ref)
            body = f"const t = ({base});"
        else:
            body = f"const t = document.querySelectorAll('table')[{max(0, int(index or 0))}];"
        rows = self._eval(
            """
            (() => {
              %s
              if (!t) return null;
              const out = [];
              for (const tr of t.querySelectorAll('tr')) {
                if (out.length >= %d) break;
                const cells = [...tr.querySelectorAll('th,td')].slice(0, %d).map(c => (c.innerText || '').trim());
                if (cells.length) out.push(cells);
              }
              return out;
            })()
            """
            % (body, max_rows, max_columns)
        )
        return {"ref": ref, "index": index, "rows": rows or []}

    def page_schema(self) -> dict[str, Any]:
        data = self.snapshot(page_size=1)
        roles: dict[str, int] = {}
        for n in data.get("nodes", []):
            roles[n["role"]] = roles.get(n["role"], 0) + 1
        return {
            "url": data.get("url"),
            "title": data.get("title"),
            "total": data.get("total"),
            "roles": roles,
        }

    # ---------- 等待 ----------
    def wait_element(self, query: str, timeout_ms: int = 5000) -> dict[str, Any]:
        deadline = time.time() + max(0, int(timeout_ms or 0)) / 1000.0
        while time.time() < deadline:
            snap = self.snapshot(page_size=1)
            for n in snap.get("nodes", []):
                if query.lower() in (n.get("name") or "").lower() or query.lower() == n.get("role"):
                    return {"found": True, "node": n}
            time.sleep(0.2)
        return {"found": False, "query": query}

    def wait_text(self, text: str, timeout_ms: int = 5000) -> dict[str, Any]:
        deadline = time.time() + max(0, int(timeout_ms or 0)) / 1000.0
        q = json.dumps(text)
        while time.time() < deadline:
            if self._eval(f"document.body && document.body.innerText.includes({q})"):
                return {"found": True, "text": text}
            time.sleep(0.2)
        return {"found": False, "text": text}

    def wait_url(self, contains: str | None = None, equals: str | None = None, timeout_ms: int = 5000):
        deadline = time.time() + max(0, int(timeout_ms or 0)) / 1000.0
        while time.time() < deadline:
            url = self._safe("location.href") or ""
            if equals and url == equals:
                return {"matched": True, "url": url}
            if contains and contains in url:
                return {"matched": True, "url": url}
            time.sleep(0.2)
        return {"matched": False, "url": self._safe("location.href")}

    def wait_stable(self, timeout_ms: int = 8000, network_idle_ms: int = 500, dom_quiet_ms: int = 300):
        deadline = time.time() + max(0, int(timeout_ms or 0)) / 1000.0
        last = None
        stable_since = time.time()
        while time.time() < deadline:
            state = self._safe("document.readyState")
            if state == "complete":
                cur = json.dumps(self.snapshot(page_size=400))
                if cur == last:
                    if (time.time() - stable_since) * 1000 >= max(dom_quiet_ms, network_idle_ms):
                        return {"stable": True, "url": self._safe("location.href")}
                else:
                    last = cur
                    stable_since = time.time()
            time.sleep(0.15)
        return {"stable": False, "url": self._safe("location.href")}

    # ---------- 网络 ----------
    def network_list(self, limit: int = 100) -> dict[str, Any]:
        inst = self._inst()
        try:
            inst.cdp.send("Network.enable")
        except Exception:
            pass
        reqs = []
        for ev in list(inst.cdp.events)[-2000:]:
            if ev.get("method") == "Network.requestWillBeSent":
                p = ev.get("params", {})
                reqs.append({
                    "requestId": p.get("requestId"),
                    "url": p.get("request", {}).get("url"),
                    "method": p.get("request", {}).get("method"),
                    "type": p.get("type"),
                })
        return {"requests": reqs[-max(1, min(int(limit or 100), 500)):], "count": len(reqs)}

    def set_offline(self, offline: bool) -> dict[str, Any]:
        inst = self._inst()
        inst.cdp.send("Network.enable")
        inst.cdp.send("Network.emulateNetworkConditions", {
            "offline": bool(offline),
            "latency": 0,
            "downloadThroughput": -1,
            "uploadThroughput": -1,
        })
        return {"offline": bool(offline)}

    # ---------- 导航历史 / 滚动 / 几何 ----------
    def back(self) -> dict[str, Any]:
        return self.history("back")

    def forward(self) -> dict[str, Any]:
        return self.history("forward")

    def scroll_into_view(self, ref: str) -> dict[str, Any]:
        self._with_ref(ref, "el.scrollIntoView({block:'center'}); return true;")
        return {"ok": True, "ref": ref}

    def scroll(self, x: int = 0, y: int = 0) -> dict[str, Any]:
        self._eval(f"window.scrollBy({int(x or 0)},{int(y or 0)})")
        return {"ok": True, "x": int(x or 0), "y": int(y or 0)}

    def rect(self, ref: str) -> dict[str, Any]:
        r = self._with_ref(
            ref,
            "const b = el.getBoundingClientRect();"
            " return {x: b.x, y: b.y, w: b.width, h: b.height, top: b.top, left: b.left};",
        )
        return {"ref": ref, "rect": r}

    # ---------- 输入（键盘 / 鼠标） ----------
    def _mods(self, mods: list[str] | None) -> int:
        m = 0
        for x in mods or []:
            x = str(x).lower()
            m |= {"alt": 1, "ctrl": 2, "control": 2, "meta": 4, "cmd": 4, "shift": 8}.get(x, 0)
        return m

    def _key_params(self, key: str, mods: int = 0) -> dict[str, Any]:
        key = str(key or "")
        special = {
            "enter": ("Enter", "Enter", 13), "tab": ("Tab", "Tab", 9),
            "escape": ("Escape", "Escape", 27), "esc": ("Escape", "Escape", 27),
            "backspace": ("Backspace", "Backspace", 8), "delete": ("Delete", "Delete", 46),
            "arrowup": ("ArrowUp", "ArrowUp", 38), "arrowdown": ("ArrowDown", "ArrowDown", 40),
            "arrowleft": ("ArrowLeft", "ArrowLeft", 37), "arrowright": ("ArrowRight", "ArrowRight", 39),
            "home": ("Home", "Home", 36), "end": ("End", "End", 35),
            "pageup": ("PageUp", "PageUp", 33), "pagedown": ("PageDown", "PageDown", 34),
            "space": (" ", "Space", 32),
        }
        low = key.lower()
        if low in special:
            k, code, vk = special[low]
            return {"key": k, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk, "modifiers": mods}
        if len(key) == 1 and key.isprintable():
            up = key.upper()
            vk = ord(up) if up.isalnum() else (32 if key == " " else 0)
            text = "" if mods else key
            return {"key": key, "code": f"Key{up}" if up.isalpha() else key, "text": text,
                    "unmodifiedText": text, "windowsVirtualKeyCode": vk, "modifiers": mods}
        return {"key": key, "windowsVirtualKeyCode": 0, "modifiers": mods}

    def _send_key(self, params: dict[str, Any], delay_ms: int = 20) -> None:
        inst = self._inst()
        down = dict(params, type="keyDown")
        up = dict(params, type="keyUp")
        down.pop("text", None)
        inst.cdp.send("Input.dispatchKeyEvent", down)
        if params.get("text"):
            inst.cdp.send("Input.dispatchKeyEvent", dict(params, type="char"))
        if delay_ms:
            time.sleep(delay_ms / 1000.0)
        inst.cdp.send("Input.dispatchKeyEvent", up)

    def press_key(self, key: str) -> dict[str, Any]:
        self._send_key(self._key_params(key))
        return {"ok": True, "key": key}

    def press_keys(self, shortcut: str, duration_ms: int = 0) -> dict[str, Any]:
        """组合键，例如 "ctrl+a"、"ctrl+shift+t"。"""
        parts = [p.strip().lower() for p in str(shortcut or "").split("+") if p.strip()]
        if not parts:
            raise PageError("组合键无效")
        key = parts[-1]
        mods = self._mods(parts[:-1])
        inst = self._inst()
        down = dict(self._key_params(key, mods), type="keyDown")
        up = dict(self._key_params(key, mods), type="keyUp")
        down.pop("text", None)
        inst.cdp.send("Input.dispatchKeyEvent", down)
        if duration_ms:
            time.sleep(int(duration_ms) / 1000.0)
        inst.cdp.send("Input.dispatchKeyEvent", up)
        return {"ok": True, "shortcut": shortcut}

    def click_point(self, x: int, y: int) -> dict[str, Any]:
        inst = self._inst()
        base = {"x": float(x), "y": float(y), "button": "left", "clickCount": 1}
        inst.cdp.send("Input.dispatchMouseEvent", dict(base, type="mouseMoved"))
        inst.cdp.send("Input.dispatchMouseEvent", dict(base, type="mousePressed"))
        inst.cdp.send("Input.dispatchMouseEvent", dict(base, type="mouseReleased"))
        return {"ok": True, "x": x, "y": y}

    def click_and_hold(self, ref: str, duration_ms: int = 300) -> dict[str, Any]:
        r = self.rect(ref).get("rect") or {}
        x = (r.get("x") or 0) + (r.get("w") or 0) / 2
        y = (r.get("y") or 0) + (r.get("h") or 0) / 2
        inst = self._inst()
        base = {"x": float(x), "y": float(y), "button": "left", "clickCount": 1}
        inst.cdp.send("Input.dispatchMouseEvent", dict(base, type="mouseMoved"))
        inst.cdp.send("Input.dispatchMouseEvent", dict(base, type="mousePressed"))
        time.sleep(max(0, int(duration_ms or 0)) / 1000.0)
        inst.cdp.send("Input.dispatchMouseEvent", dict(base, type="mouseReleased"))
        return {"ok": True, "ref": ref, "x": x, "y": y}

    def drag(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 200) -> dict[str, Any]:
        inst = self._inst()
        start = {"x": float(x1), "y": float(y1), "button": "left", "clickCount": 1}
        inst.cdp.send("Input.dispatchMouseEvent", dict(start, type="mouseMoved"))
        inst.cdp.send("Input.dispatchMouseEvent", dict(start, type="mousePressed"))
        steps = 8
        for i in range(1, steps + 1):
            x = x1 + (x2 - x1) * i / steps
            y = y1 + (y2 - y1) * i / steps
            inst.cdp.send("Input.dispatchMouseEvent", {
                "type": "mouseMoved", "x": float(x), "y": float(y), "button": "left", "buttons": 1,
            })
            if duration_ms:
                time.sleep(int(duration_ms) / 1000.0 / steps)
        inst.cdp.send("Input.dispatchMouseEvent", {
            "type": "mouseReleased", "x": float(x2), "y": float(y2), "button": "left", "clickCount": 1,
        })
        return {"ok": True, "from": [x1, y1], "to": [x2, y2]}

    def handle_dialog(self, accept: bool, prompt_text: str | None = None) -> dict[str, Any]:
        inst = self._inst()
        params: dict[str, Any] = {"accept": bool(accept)}
        if prompt_text is not None:
            params["promptText"] = str(prompt_text)
        try:
            inst.cdp.send("Page.handleJavaScriptDialog", params)
        except Exception as exc:  # 没有 dialog 时会报错
            return {"ok": False, "detail": str(exc)[:200]}
        return {"ok": True, "accept": bool(accept)}

    # ---------- 文件 / 目标 / 下载 ----------
    def set_input_files(self, ref: str, paths: list[str]) -> dict[str, Any]:
        inst = self._inst()
        expr = f"(window.__obRefs && window.__obRefs[{json.dumps(ref)}])"
        r = inst.cdp.send("Runtime.evaluate", {"expression": expr, "returnByValue": False})
        object_id = r.get("result", {}).get("objectId")
        if not object_id:
            raise PageError("元素引用已失效，请重新读取页面")
        inst.cdp.send("DOM.setFileInputFiles", {"files": [str(p) for p in paths], "objectId": object_id})
        return {"ok": True, "ref": ref, "files": list(paths)}

    def targets(self) -> dict[str, Any]:
        inst = self._inst()
        r = inst.cdp.send("Target.getTargets")
        return {"targets": r.get("targetInfos", [])}

    def wait_download(self, filename_contains: str | None = None, timeout_ms: int = 10000) -> dict[str, Any]:
        deadline = time.time() + max(0, int(timeout_ms or 0)) / 1000.0
        while time.time() < deadline:
            for ev in reversed(list(self._inst().cdp.events)):
                if ev.get("method") in ("Page.downloadWillBegin", "Browser.downloadWillBegin"):
                    fn = ev.get("params", {}).get("suggestedFilename", "")
                    if not filename_contains or filename_contains in fn:
                        return {"downloaded": True, "filename": fn}
            time.sleep(0.2)
        return {"downloaded": False, "filename": None}

    # ---------- 网络细节 / HAR ----------
    def network_get(self, request_id: str, include_body: bool = False) -> dict[str, Any]:
        inst = self._inst()
        found: dict[str, Any] = {"requestId": request_id}
        for ev in list(inst.cdp.events)[-5000:]:
            if ev.get("params", {}).get("requestId") != request_id:
                continue
            method = ev.get("method")
            if method == "Network.requestWillBeSent":
                req = ev["params"].get("request", {})
                found["request"] = {
                    "url": req.get("url"), "method": req.get("method"),
                    "headers": req.get("headers"), "postData": req.get("postData"),
                }
            elif method == "Network.responseReceived":
                resp = ev["params"].get("response", {})
                found["response"] = {
                    "status": resp.get("status"), "headers": resp.get("headers"),
                    "mimeType": resp.get("mimeType"), "url": resp.get("url"),
                }
            elif method == "Network.loadingFinished":
                found["finished"] = True
        if include_body:
            try:
                body = inst.cdp.send("Network.getResponseBody", {"requestId": request_id})
                found["body"] = body.get("body", "")
                found["bodyBase64Encoded"] = bool(body.get("base64Encoded"))
            except Exception as exc:
                found["bodyError"] = str(exc)[:200]
        return found

    def har_start(self) -> dict[str, Any]:
        inst = self._inst()
        try:
            inst.cdp.send("Network.enable")
        except Exception:
            pass
        self._har_start = len(inst.cdp.events)
        self._har_active = True
        return {"ok": True, "started": True}

    def har_stop(self) -> dict[str, Any]:
        inst = self._inst()
        if not getattr(self, "_har_active", False):
            raise PageError("没有进行中的 HAR 记录")
        start = getattr(self, "_har_start", 0)
        entries = []
        for ev in list(inst.cdp.events)[start:]:
            if ev.get("method") == "Network.responseReceived":
                p = ev.get("params", {})
                resp = p.get("response", {})
                entries.append({
                    "requestId": p.get("requestId"),
                    "url": resp.get("url"), "status": resp.get("status"),
                    "mimeType": resp.get("mimeType"),
                    "timing": p.get("timings"),
                })
        self._har_active = False
        return {"entries": entries, "count": len(entries)}
