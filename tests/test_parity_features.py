"""全量对齐 Prism 特性测试：
1) SOCKS5 认证本地桥接（模拟 RFC 1928/1929 鉴权代理 + HTTP echo 目标）
2) 窗口键鼠群控同步（真实双开 + dispatch-input + start/stop syncInput）
3) 硬件画像模板 + 字体一致性校验（API + 真实运行环境 font-audit）
4) MCP 会话级管理（HTTP + McpServer tools）
5) 多语言 i18n（/api/ui-language + zh-CN/en-US locale 完整性）
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob import hardware_profiles
from ob.mcp import McpServer
from ob.paths import TempDir
from ob.proxybridge import ProxyBridge, _recv_exact
from ob.scheduler import AuditLog, SchedulerManager, TaskStore
from ob.server import create_server
from ob.session import SessionManager
from ob.store import ProfileStore

OK = True


def check(cond, label, detail=""):
    global OK
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
    OK = OK and bool(cond)


def _req(url, method="GET", payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


class _MockSocks5AuthServer:
    """极简 RFC 1928 + RFC 1929 鉴权 SOCKS5 代理服务器。"""

    def __init__(self, expected_user: str, expected_pass: str):
        self.expected_user = expected_user
        self.expected_pass = expected_pass
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.sock.settimeout(0.5)
        self.stop_evt = threading.Event()
        self.auth_seen: list[tuple[str, str, bool]] = []
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.stop_evt.set()
        try:
            self.sock.close()
        except Exception:
            pass

    def _loop(self):
        while not self.stop_evt.is_set():
            try:
                c, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    def _handle(self, c: socket.socket):
        remote = None
        try:
            c.settimeout(5)
            ver, nmethods = _recv_exact(c, 2)
            methods = _recv_exact(c, nmethods)
            if ver != 5 or 2 not in methods:
                c.sendall(b"\x05\xff")
                return
            c.sendall(b"\x05\x02")
            aver, ulen = _recv_exact(c, 2)
            user = _recv_exact(c, ulen).decode("utf-8")
            plen = _recv_exact(c, 1)[0]
            pwd = _recv_exact(c, plen).decode("utf-8")
            ok = (aver == 1 and user == self.expected_user and pwd == self.expected_pass)
            self.auth_seen.append((user, pwd, ok))
            if not ok:
                c.sendall(b"\x01\x01")
                return
            c.sendall(b"\x01\x00")
            rver, cmd, _rsv, atyp = _recv_exact(c, 4)
            if rver != 5 or cmd != 1:
                c.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            if atyp == 1:
                host = socket.inet_ntoa(_recv_exact(c, 4))
            elif atyp == 3:
                dlen = _recv_exact(c, 1)[0]
                host = _recv_exact(c, dlen).decode("utf-8")
            else:
                host = socket.inet_ntop(socket.AF_INET6, _recv_exact(c, 16))
            port = int.from_bytes(_recv_exact(c, 2), "big")
            remote = socket.create_connection((host, port), timeout=5)
            c.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            ProxyBridge._relay(c, remote, timeout=10)
        except Exception:
            pass
        finally:
            for s in (c, remote):
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass


def _socks5_client_get(proxy_port: int, target_host: str, target_port: int, path: str = "/") -> bytes:
    """用无认证 SOCKS5 客户端连本地 ProxyBridge，请求目标 HTTP 服务。"""
    s = socket.create_connection(("127.0.0.1", proxy_port), timeout=5)
    try:
        s.sendall(b"\x05\x01\x00")
        resp = _recv_exact(s, 2)
        if resp != b"\x05\x00":
            raise RuntimeError(f"handshake failed: {resp!r}")
        hb = target_host.encode("utf-8")
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(hb)]) + hb + target_port.to_bytes(2, "big"))
        rh = _recv_exact(s, 4)
        if rh[1] != 0:
            raise RuntimeError(f"connect rejected: {rh!r}")
        _atyp, _rest = ProxyBridge._read_socks5_addr(s) if False else (rh[3], b"")
        if rh[3] == 1:
            _recv_exact(s, 6)
        elif rh[3] == 3:
            _recv_exact(s, _recv_exact(s, 1)[0] + 2)
        else:
            _recv_exact(s, 18)
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: {target_host}\r\nConnection: close\r\n\r\n".encode("ascii"))
        data = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
        return data
    finally:
        s.close()


class _EchoHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"SOCKS5_OK"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main() -> int:
    # ================= 1. SOCKS5 认证本地桥接 =================
    echo = HTTPServer(("127.0.0.1", 0), _EchoHandler)
    echo_port = echo.server_address[1]
    threading.Thread(target=echo.serve_forever, daemon=True).start()
    mock_socks = _MockSocks5AuthServer("obuser", "obpass").start()
    bridge_ok = ProxyBridge(f"socks5://obuser:obpass@127.0.0.1:{mock_socks.port}").start()
    bridge_bad = ProxyBridge(f"socks5://obuser:wrong@127.0.0.1:{mock_socks.port}").start()
    try:
        check(bridge_ok.local_url.startswith("socks5://127.0.0.1:"), "SOCKS5 桥接返回本地 socks5:// 地址")
        raw = _socks5_client_get(bridge_ok.port, "127.0.0.1", echo_port)
        check(b"SOCKS5_OK" in raw, "SOCKS5 正确凭据穿透目标 HTTP")
        rejected = False
        try:
            _socks5_client_get(bridge_bad.port, "127.0.0.1", echo_port)
        except Exception:
            rejected = True
        check(rejected, "SOCKS5 错误凭据被拒绝")
        check(any(ok for _, _, ok in mock_socks.auth_seen) and any(not ok for _, _, ok in mock_socks.auth_seen),
              "上游 SOCKS5 收到并区分正确/错误账密")
    finally:
        bridge_ok.stop()
        bridge_bad.stop()
        mock_socks.stop()
        echo.shutdown()
        echo.server_close()

    with TempDir() as td:
        td = Path(td)
        st = ProfileStore(td / "profiles")
        sm = SessionManager(st)
        srv = create_server(st, sm, host="127.0.0.1", port=0)
        host, port = srv.server_address[:2]
        base = f"http://{host}:{port}"
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        launched = []
        try:
            # ================= 2. 硬件画像模板 =================
            code, hw = _req(f"{base}/api/hardware-profiles")
            tpls = hw.get("profiles") or []
            check(code == 200 and len(tpls) >= 8, "硬件画像模板列表 >= 8", f"n={len(tpls)}")
            picked = hardware_profiles.pick_by_seed(42, "macos")
            check(picked["os"] == "macos", "按 seed/OS 选取硬件画像模板")
            profs = _req(f"{base}/api/profiles")[1]["profiles"]
            p0, p1 = profs[0]["id"], profs[1]["id"]
            target_tpl = next(t for t in tpls if t["id"] == "macos-m2-1440")
            code, applied = _req(f"{base}/api/profiles/{p0}/apply-hardware-profile", "POST",
                                 {"hardwareProfileId": target_tpl["id"]})
            fp0 = applied["profile"]["fingerprint"]
            check(code == 200 and fp0["hardware_profile_id"] == target_tpl["id"]
                  and fp0["webgl"]["renderer"] == target_tpl["webgl"]["renderer"],
                  "应用硬件画像模板写入 WebGL/OS/屏幕")

            # ================= 3. 多语言 i18n =================
            code, ls = _req(f"{base}/api/ui-language")
            check(code == 200 and ls["language"] == "zh-CN", "默认 UI 语言为 zh-CN")
            code, ls = _req(f"{base}/api/ui-language", "POST", {"language": "en-US"})
            check(code == 200 and ls["language"] == "en-US", "切换 UI 语言为 en-US 并持久化")
            code, _ = _req(f"{base}/api/ui-language", "POST", {"language": "xx-YY"})
            check(code == 400, "非法语言代码返回 400")
            zh = json.loads((Path(__file__).resolve().parent.parent / "static" / "locales" / "zh-CN.json").read_text(encoding="utf-8"))
            en = json.loads((Path(__file__).resolve().parent.parent / "static" / "locales" / "en-US.json").read_text(encoding="utf-8"))
            check(set(zh.keys()) == set(en.keys()) and len(zh) >= 40, "zh-CN 与 en-US locale 键集合完全对齐", f"keys={len(zh)}")

            # ================= 4. MCP 会话级管理 =================
            code, ms = _req(f"{base}/api/mcp/sessions/start", "POST", {"name": "测试会话", "profileIds": [p0]})
            sid = ms["session"]["id"]
            check(code == 201 and ms["session"]["status"] == "active", "HTTP 创建 MCP 会话")
            code, mlist = _req(f"{base}/api/mcp/sessions")
            check(code == 200 and any(s["id"] == sid for s in mlist["sessions"]), "HTTP 列出 MCP 会话")
            code, mstop = _req(f"{base}/api/mcp/sessions/{sid}/stop", "POST", {})
            check(code == 200 and mstop["session"]["status"] == "stopped", "HTTP 结束 MCP 会话")

            sched = SchedulerManager(TaskStore(st.vault), sm, AuditLog(st.vault))
            mcp = McpServer(st, sm, sched, st.vault, session_store=srv.app_state.mcp_sessions)
            r = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                            "params": {"name": "ob_session_start", "arguments": {"name": "AI会话"}}})
            check(r["result"]["isError"] is False, "MCP 工具 ob_session_start 正常")
            r2 = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                             "params": {"name": "ob_session_list", "arguments": {}}})
            check(r2["result"]["isError"] is False and "AI会话" in r2["result"]["content"][0]["text"],
                  "MCP 工具 ob_session_list 含新建会话")

            # ================= 5. 字体一致性校验 + 窗口键鼠群控 =================
            for pid in (p0, p1):
                code, body = _req(f"{base}/api/profiles/{pid}/launch", "POST", {"url": "about:blank"})
                check(code == 200, f"启动环境 ({pid[:6]})", body.get("error", ""))
                if code == 200:
                    launched.append(pid)

            code, fa = _req(f"{base}/api/profiles/{p0}/font-audit")
            audit = fa.get("audit") or {}
            check(code == 200 and "score" in audit and "detectedCount" in audit and audit["claimedOs"] == "macos",
                  "字体一致性校验 API 返回报告", f"score={audit.get('score')} detected={audit.get('detectedCount')}")

            # 注入简单输入测试页验证 dispatch-input 与 start(syncInput=True)
            test_html = (
                "data:text/html,"
                "<input id='inp' autofocus style='width:200px;height:40px;position:fixed;left:10px;top:10px'>"
                "<button id='btn' style='width:120px;height:40px;position:fixed;left:10px;top:70px'"
                " onclick=\"window.__clicked=(window.__clicked||0)+1\">OK</button>"
            )
            _req(f"{base}/api/window-sync/visit", "POST", {"url": test_html})
            time.sleep(0.5)
            code, ws = _req(f"{base}/api/window-sync/start", "POST",
                            {"masterId": p0, "slaveIds": [p1], "syncUrl": False, "syncInput": True})
            check(code == 200 and ws["active"] and ws["syncInput"], "启动键鼠群控同步")

            # 点击从窗口按钮 (x=60, y=90)
            _req(f"{base}/api/window-sync/dispatch-input", "POST",
                 {"profileIds": [p1], "event": {"type": "mousedown", "x": 60, "y": 90, "button": "left"}})
            _req(f"{base}/api/window-sync/dispatch-input", "POST",
                 {"profileIds": [p1], "event": {"type": "mouseup", "x": 60, "y": 90, "button": "left"}})
            clicked = sm._instances[p1].cdp.evaluate("window.__clicked || 0", await_promise=False)
            check(clicked >= 1, "dispatch-input 鼠标点击触发目标窗口 button", f"clicked={clicked}")

            # 聚焦输入框并注入文本
            sm._instances[p1].cdp.evaluate("document.getElementById('inp').focus()", await_promise=False)
            _req(f"{base}/api/window-sync/dispatch-input", "POST",
                 {"profileIds": [p1], "event": {"type": "text", "text": "hello群控"}})
            val = sm._instances[p1].cdp.evaluate("document.getElementById('inp').value", await_promise=False)
            check(val == "hello群控", "dispatch-input text 注入中英文文本", repr(val))

            # 验证主窗口绑定回调链路（触发 master 侧 JS 点击，由 Runtime.bindingCalled 广播到 slave）
            sm._instances[p0].cdp.evaluate(
                "window.__obSyncInput(JSON.stringify({type:'text', text:'FROM_MASTER'}))",
                await_promise=False,
            )
            sm._instances[p1].cdp.evaluate("document.getElementById('inp').value=''; document.getElementById('inp').focus()", await_promise=False)
            # 再发一次确保焦点已切
            sm._instances[p0].cdp.evaluate(
                "window.__obSyncInput(JSON.stringify({type:'text', text:'FROM_MASTER'}))",
                await_promise=False,
            )
            deadline = time.time() + 5
            synced_val = ""
            while time.time() < deadline:
                synced_val = sm._instances[p1].cdp.evaluate("document.getElementById('inp').value", await_promise=False) or ""
                if "FROM_MASTER" in synced_val:
                    break
                time.sleep(0.15)
            check("FROM_MASTER" in synced_val, "主控 binding 事件自动广播到从窗口", repr(synced_val))

            ws_after = _req(f"{base}/api/window-sync/status")[1]
            check(ws_after.get("inputEvents", 0) >= 3, "窗口同步状态记录转发事件数", str(ws_after.get("inputEvents")))
            _req(f"{base}/api/window-sync/stop", "POST", {})
        finally:
            try:
                srv.app_state.shutdown()
            except Exception:
                pass
            for pid in launched:
                try:
                    sm.close(pid)
                except Exception:
                    pass
            srv.shutdown()
            srv.server_close()
            sm.close_all()

    print("\n" + ("PARITY 全部通过" if OK else "PARITY 存在失败"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
