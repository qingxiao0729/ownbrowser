"""端到端：真实浏览器打开 Web 控制台，验证列表渲染与按钮可用。"""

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


def main() -> int:
    ok = True

    def check(cond, label, detail=""):
        nonlocal ok
        print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
        ok = ok and bool(cond)

    td = str(TempDir().__enter__())
    st = ProfileStore(td)
    sm = SessionManager(st)
    srv = create_server(st, sm, host="127.0.0.1", port=0)
    host, port = srv.server_address[:2]
    base = f"http://{host}:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    chrome = find_chrome()
    inst = BrowserInstance(Profile(name="ui"), chrome, Path(td) / "ui-profile")
    try:
        inst.launch(connect=True)
        inst.cdp.send("Page.enable")
        inst.cdp.send("Page.navigate", {"url": base + "/"})
        # 等页面与控制台加载完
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
        check(ready, "控制台页面加载并渲染 profile 列表")

        n = inst.cdp.evaluate("document.querySelectorAll('.pitem').length", await_promise=False)
        check(n >= 3, "列表项 >= 3", f"n={n}")

        title = inst.cdp.evaluate("document.title", await_promise=False)
        check("OwnBrowser" in (title or ""), "页面标题正确", title)

        # 点击第一个 profile → 编辑器出现
        inst.cdp.evaluate("document.querySelector('.pitem').click()", await_promise=False)
        time.sleep(1.0)
        visible = inst.cdp.evaluate(
            "!document.getElementById('editor').classList.contains('hidden')",
            await_promise=False,
        )
        check(visible, "点击列表项打开编辑器")

        ua = inst.cdp.evaluate("document.getElementById('f-user_agent').value", await_promise=False)
        check(bool(ua) and "Mozilla" in ua, "表单回填 user-agent", str(ua)[:50])

        # 切 tab
        tab_ok = inst.cdp.evaluate(
            "(() => { document.querySelector('.tab[data-tab=\"hardware\"]').click();"
            " const p = document.querySelector('.pane[data-pane=\"hardware\"]');"
            " return !p.classList.contains('hidden'); })()",
            await_promise=False,
        )
        check(bool(tab_ok), "切换 tab 生效")

        # 新建 profile（走真实 API）
        before = inst.cdp.evaluate("document.querySelectorAll('.pitem').length", await_promise=False)
        inst.cdp.evaluate("document.getElementById('btn-new').click()", await_promise=False)
        deadline = time.time() + 15
        after = before
        while time.time() < deadline:
            after = inst.cdp.evaluate("document.querySelectorAll('.pitem').length", await_promise=False)
            if after > before:
                break
            time.sleep(0.3)
        check(after == before + 1, "点「新建」后列表 +1", f"{before} -> {after}")

        # 清理新建的
        pid_new = st.list()[-1].id if st.list() else None
        if pid_new:
            st.delete(pid_new)
    finally:
        try:
            inst.close()
        except Exception:
            pass
        srv.shutdown()
        srv.server_close()
        sm.close_all()

    print("\n" + ("UI 自检通过" if ok else "UI 自检失败"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
