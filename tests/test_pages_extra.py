"""真实浏览器：验证新增页面控制方法（键盘/滚动/几何/坐标点击/目标/网络）。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob.models import Profile
from ob.pages import PageController
from ob.paths import TempDir
from ob.randomize import random_fingerprint
from ob.session import SessionManager
from ob.store import ProfileStore

OK = True


def check(cond, label, detail=""):
    global OK
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
    OK = OK and bool(cond)


def main() -> int:
    with TempDir() as td:
        st = ProfileStore(Path(td) / "profiles")
        sm = SessionManager(st)
        fp = random_fingerprint(seed=21)
        fp.kernel = "cdp"
        p = st.save(Profile(name="pages", fingerprint=fp))
        page = Path(td) / "page.html"
        page.write_text(
            "<!doctype html><meta charset='utf-8'><title>pages</title>"
            "<body style='height:3000px'><div id=t style='height:100px'>"
            "<input id=i type=text><button id=b onclick=\"this.textContent='ok'\">go</button>"
            "</div><script>window.__keys=[];document.addEventListener('keydown',e=>window.__keys.push(e.key));</script></body>",
            encoding="utf-8",
        )
        try:
            sm.launch(p.id, url=page.as_uri())
            c = PageController(sm, p.id)
            snap = c.snapshot(page_size=50)
            check(bool(snap["nodes"]), "snapshot 有节点")
            check("rect" in c.rect(snap["nodes"][0]["ref"]), "rect")
            c.scroll(0, 300)
            y = sm._instances[p.id].cdp.evaluate("window.scrollY")
            check(y >= 200, "scroll 生效", str(y))
            c.press_key("a")
            keys = sm._instances[p.id].cdp.evaluate("window.__keys.join(',')")
            check("a" in keys, "press_key 触发 keydown", keys)
            c.press_keys("ctrl+b")
            keys = sm._instances[p.id].cdp.evaluate("window.__keys.join(',')")
            check("b" in keys, "press_keys 组合键", keys)
            t = c.targets()
            check(len(t.get("targets", [])) >= 1, "targets")
            # 滚动回顶部后按坐标点按钮
            c.scroll(0, -10000)
            btn = next((n for n in c.snapshot(page_size=50)["nodes"] if n["tag"] == "button"), None)
            if btn:
                r = c.rect(btn["ref"])["rect"]
                c.click_point(r["x"] + r["w"] / 2, r["y"] + r["h"] / 2)
                time.sleep(0.3)
                txt = sm._instances[p.id].cdp.evaluate("document.getElementById('b').textContent")
                check(txt == "ok", "click_point 生效", txt)
            # HAR
            c.har_start()
            c.reload()
            time.sleep(0.6)
            har = c.har_stop()
            check(har["count"] >= 1, "har 记录", str(har["count"]))
        finally:
            sm.close_all()
    print("\n" + ("全部通过" if OK else "存在失败"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
