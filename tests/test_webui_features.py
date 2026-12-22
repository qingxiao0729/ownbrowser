"""UI 端到端：验证计划任务 / 自动化 API / MCP 三个视图能渲染与交互。"""

import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob.paths import TempDir

from ob.launcher import BrowserInstance, find_chrome
from ob.models import Profile
from ob.server import create_server
from ob.session import SessionManager
from ob.store import ProfileStore

OK = True


def check(cond, label, detail=""):
    global OK
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
    OK = OK and bool(cond)


def main() -> int:
    td = str(TempDir().__enter__())
    st = ProfileStore(Path(td) / "profiles")
    sm = SessionManager(st)
    srv = create_server(st, sm, host="127.0.0.1", port=0)
    host, port = srv.server_address[:2]
    base = f"http://{host}:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    inst = BrowserInstance(Profile(name="ui"), find_chrome(), Path(td) / "ui-profile")
    try:
        inst.launch(connect=True)
        inst.cdp.send("Page.enable")
        inst.cdp.send("Page.navigate", {"url": base + "/"})
        deadline = time.time() + 20
        ready = False
        while time.time() < deadline:
            try:
                if inst.cdp.evaluate("document.readyState", await_promise=False) == "complete":
                    n = inst.cdp.evaluate("document.querySelectorAll('.pitem').length", await_promise=False)
                    if n and n >= 3:
                        ready = True
                        break
            except Exception:
                pass
            time.sleep(0.3)
        check(ready, "控制台加载 + 环境列表渲染")
        check(inst.cdp.evaluate("document.querySelectorAll('.topnav-btn').length", await_promise=False) == 12,
              "顶部 12 个视图按钮")

        # 切到计划任务
        inst.cdp.evaluate("document.querySelector('.topnav-btn[data-view=\"scheduler\"]').click()", await_promise=False)
        time.sleep(0.8)
        check(inst.cdp.evaluate("!document.getElementById('view-scheduler').classList.contains('hidden')",
                                await_promise=False), "切到计划任务视图")
        check("最大并发" in (inst.cdp.evaluate("document.getElementById('scheduler-status').textContent",
                                               await_promise=False) or ""), "计划任务状态条渲染")

        # 打开新建任务模态框并创建
        inst.cdp.evaluate("document.getElementById('btn-task-new').click()", await_promise=False)
        time.sleep(0.3)
        check(not inst.cdp.evaluate("document.getElementById('task-modal').classList.contains('hidden')",
                                    await_promise=False), "新建任务模态框打开")
        inst.cdp.evaluate(
            "(() => { document.getElementById('t-name').value='UI 任务';"
            " document.getElementById('t-time').value='09:00';"
            " document.getElementById('t-submit').click(); })()",
            await_promise=False,
        )
        deadline = time.time() + 10
        rows = 0
        while time.time() < deadline:
            rows = inst.cdp.evaluate("document.querySelectorAll('#task-table tbody tr').length", await_promise=False)
            if rows:
                break
            time.sleep(0.3)
        check(rows == 1, "UI 创建任务后表格出现 1 行", f"rows={rows}")
        check("UI 任务" in (inst.cdp.evaluate("document.querySelector('#task-table tbody tr').innerText",
                                             await_promise=False) or ""), "表格显示任务名")

        # 切到自动化 API
        inst.cdp.evaluate("document.querySelector('.topnav-btn[data-view=\"automation\"]').click()", await_promise=False)
        time.sleep(0.5)
        check("已停止" in (inst.cdp.evaluate("document.getElementById('automation-status').textContent",
                                             await_promise=False) or ""), "自动化 API 初始状态")
        inst.cdp.evaluate("document.getElementById('btn-automation-start').click()", await_promise=False)
        deadline = time.time() + 10
        running = False
        while time.time() < deadline:
            if "运行中" in (inst.cdp.evaluate("document.getElementById('automation-status').textContent",
                                              await_promise=False) or ""):
                running = True
                break
            time.sleep(0.3)
        check(running, "UI 启动自动化 API")
        tok = inst.cdp.evaluate("document.getElementById('automation-token').textContent", await_promise=False) or ""
        check("accessToken：" in tok and "已生成" not in tok, "UI 显示 accessToken")
        inst.cdp.evaluate("document.getElementById('btn-automation-stop').click()", await_promise=False)
        time.sleep(0.8)
        check("已停止" in (inst.cdp.evaluate("document.getElementById('automation-status').textContent",
                                             await_promise=False) or ""), "UI 停止自动化 API")

        # 切到 MCP
        inst.cdp.evaluate("document.querySelector('.topnav-btn[data-view=\"mcp\"]').click()", await_promise=False)
        time.sleep(0.6)
        check("MCP（本地 AI 控制）" in (inst.cdp.evaluate("document.querySelector('#view-mcp h2').textContent",
                                                          await_promise=False) or ""), "MCP 视图渲染")
        n = inst.cdp.evaluate("document.querySelectorAll('#mcp-profiles input[type=checkbox]').length", await_promise=False)
        check(n >= 3, "MCP 视图列出环境授权开关", f"n={n}")
    finally:
        try:
            inst.close()
        except Exception:
            pass
        try:
            srv.app_state.scheduler.shutdown()
        except Exception:
            pass
        srv.shutdown()
        srv.server_close()
        sm.close_all()

    print("\n" + ("UI 自检通过" if OK else "UI 自检失败"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
