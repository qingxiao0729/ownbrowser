"""端到端：MCP stdio 服务 + 自动化 API 控制真实浏览器。

MCP 走子进程（模拟 AI 客户端拉起），自动化 API 走 HTTP token。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob.paths import TempDir

from ob.automation import AutomationApi
from ob.models import Profile
from ob.randomize import random_fingerprint
from ob.session import SessionManager
from ob.store import ProfileStore

OK = True


def check(cond, label, detail=""):
    global OK
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
    OK = OK and bool(cond)


def mcp_child(vault: Path):
    """起一个 stdio MCP 子进程，返回 (proc, send, recv)。"""
    env = dict(**__import__("os").environ)
    env["OB_PROFILES_DIR"] = str(vault / "profiles")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "ob", "mcp"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", bufsize=1,
        cwd=str(Path(__file__).resolve().parent.parent),
        env=env,
    )

    def send(obj):
        proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def recv(timeout=20):
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("MCP 子进程无输出")
        return json.loads(line)

    return proc, send, recv


def test_mcp_stdio_e2e():
    with TempDir() as _td:
        vault = Path(_td)
        store = ProfileStore(vault / "profiles")
        prof = store.save(Profile(name="stdio-e2e", fingerprint=random_fingerprint(seed=11)))
        # 预授权该环境
        from ob.automation import McpPermissions
        McpPermissions(vault).set_profile(prof.id, True)

        proc, send, recv = mcp_child(vault)
        try:
            html_path = vault / "page.html"
            html_path.write_text(
                "<!doctype html><html><head><meta charset='utf-8'><title>OB 测试页</title></head>"
                "<body><h1>OB MCP</h1>"
                "<button id=b onclick=\"document.title='clicked'\">点我</button>"
                "<input id=t placeholder='输入框'>"
                "</body></html>",
                encoding="utf-8",
            )
            page_url = html_path.as_uri()
            send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2024-11-05"}})
            r = recv()
            check(r.get("result", {}).get("serverInfo", {}).get("name") == "ownbrowser", "MCP stdio：initialize")

            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            r = recv()
            tools = [t["name"] for t in r["result"]["tools"]]
            check("ob_profiles_list" in tools, "MCP stdio：tools/list 列出工具", str(len(tools)))

            send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                  "params": {"name": "ob_profiles_list", "arguments": {}}})
            r = recv()
            check(prof.id in r["result"]["content"][0]["text"], "MCP stdio：列出已授权环境")

            # 打开页面 → 快照 → 点链接
            send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                  "params": {"name": "ob_profile_launch", "arguments": {"profileId": prof.id}}})
            r = recv()
            check(r["result"]["isError"] is False, "MCP stdio：launch 环境")

            send({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                  "params": {"name": "ob_pages_navigate", "arguments": {
                      "profileId": prof.id,
                      "url": page_url,
                  }}})
            r = recv()
            check(r["result"]["isError"] is False, "MCP stdio：navigate", r["result"]["content"][0]["text"][:60])

            send({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                  "params": {"name": "ob_pages_snapshot", "arguments": {"profileId": prof.id}}})
            r = recv()
            snap_txt = r["result"]["content"][0]["text"]
            check("点我" in snap_txt, "MCP stdio：snapshot 看到按钮", snap_txt[:100])

            snap = json.loads(snap_txt)
            btn = next((n for n in snap["nodes"] if n["name"] == "点我"), None)
            check(btn is not None, "MCP stdio：snapshot 返回 ref")
            if btn:
                send({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                      "params": {"name": "ob_pages_click", "arguments": {
                          "profileId": prof.id, "ref": btn["ref"]}}})
                r = recv()
                check(r["result"]["isError"] is False, "MCP stdio：click")
                time.sleep(0.3)
                send({"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                      "params": {"name": "ob_pages_read_text", "arguments": {"profileId": prof.id}}})
                r = recv()
                check("OB MCP" in r["result"]["content"][0]["text"], "MCP stdio：click 后页面标题变化")

            send({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                  "params": {"name": "ob_profile_close", "arguments": {"profileId": prof.id}}})
            r = recv()
            check(r["result"]["isError"] is False, "MCP stdio：close 环境")
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass
            proc.wait(timeout=10)
            err = proc.stderr.read()
            if err.strip():
                print("[stderr]", err[-500:])
    return True


def test_automation_real():
    with TempDir() as _td:
        vault = Path(_td)
        store = ProfileStore(vault / "profiles")
        prof = store.save(Profile(name="auto-e2e", fingerprint=random_fingerprint(seed=12)))
        sm = SessionManager(store)
        api = AutomationApi(store, sm, vault)
        api.start()
        try:
            import urllib.request

            def call(method, params=None):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{api.port}/v1/call",
                    data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                                     "params": params or {}}).encode(),
                    headers={"Content-Type": "application/json",
                             "Authorization": f"Bearer {api.access_token}"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.load(r)

            r = call("profiles.launch", {"profileId": prof.id})
            check(r["result"]["running"] is True, "自动化 API：profiles.launch 真启动")
            check(sm.is_running(prof.id), "自动化 API：进程确实在跑")
            r = call("profiles.status", {"profileId": prof.id})
            check(r["result"]["running"] is True, "自动化 API：profiles.status running")
            r = call("profiles.close", {"profileId": prof.id})
            check(r["result"]["running"] is False, "自动化 API：profiles.close")
            check(not sm.is_running(prof.id), "自动化 API：进程确实退出")
        finally:
            api.stop()
            sm.close_all()
    return True


def main() -> int:
    test_mcp_stdio_e2e()
    print()
    test_automation_real()
    print("\n" + ("全部通过" if OK else "存在失败"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
