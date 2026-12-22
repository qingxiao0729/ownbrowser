"""UI 端到端：代理库 / 扩展 / 备份 / 存储 / 回收站 五个视图 + 编辑器里的代理选择器、扩展绑定、Cookie 导入导出。

真实 Chrome 打开控制台，用 CDP 点按钮、填表单，再回头核对后端落盘结果。
"""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.request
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


def _req(url, method="GET", payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def main() -> int:
    with TempDir() as td:
        td = Path(td)
        st = ProfileStore(td / "profiles")
        sm = SessionManager(st)
        srv = create_server(st, sm, host="127.0.0.1", port=0)
        host, port = srv.server_address[:2]
        base = f"http://{host}:{port}"
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        ext_src = td / "ext-src"
        ext_src.mkdir()
        (ext_src / "manifest.json").write_text(
            json.dumps({"name": "UI 扩展", "version": "1.2.3", "manifest_version": 3}), encoding="utf-8")

        inst = BrowserInstance(Profile(name="ui"), find_chrome(), td / "ui-profile")
        launched_pid = None
        try:
            inst.launch(connect=True)
            cdp = inst.cdp
            cdp.send("Page.enable")
            try:  # 导出 Cookie 会触发下载，测试里拒绝下载，避免往用户目录写文件
                cdp.send("Page.setDownloadBehavior", {"behavior": "deny"})
            except Exception:
                pass
            cdp.send("Page.navigate", {"url": base + "/"})

            def js(expr, wait=False):
                return cdp.evaluate(expr, await_promise=wait)

            def wait_for(expr, timeout=15.0):
                deadline = time.time() + timeout
                last = None
                while time.time() < deadline:
                    try:
                        last = js(expr)
                        if last:
                            return last
                    except Exception:
                        pass
                    time.sleep(0.25)
                return last

            def view(name):
                js(f"document.querySelector('.topnav-btn[data-view=\"{name}\"]').click()")

            def rows(table):
                return js(f"document.querySelectorAll('#{table} tbody tr:not(:has(.empty-row))').length")

            check(bool(wait_for("document.readyState === 'complete' && document.querySelectorAll('.pitem').length >= 3"
                                " && !!state.current")), "控制台加载 + 默认选中第一个环境")
            js("window.confirm = () => true")  # 所有确认框直接通过
            check(js("document.querySelectorAll('.topnav-btn').length") == 12, "顶部 12 个视图按钮")
            first_pid = js("state.currentId")

            # ================= 代理库 =================
            view("proxies")
            check(bool(wait_for("!document.getElementById('view-proxies').classList.contains('hidden')"
                                " && document.getElementById('proxy-status').textContent.includes('共 0 条')")),
                  "代理库视图打开，初始为空")
            js("document.getElementById('btn-proxy-new').click()")
            check(not js("document.getElementById('proxy-modal').classList.contains('hidden')"), "新增代理模态框打开")
            js("""(() => {
                document.getElementById('px-name').value = 'UI 代理';
                document.getElementById('px-protocol').value = 'http';
                document.getElementById('px-host').value = '10.0.0.1';
                document.getElementById('px-port').value = '8080';
                document.getElementById('px-tags').value = 'us,test';
                document.getElementById('px-submit').click();
            })()""")
            check(wait_for("document.querySelectorAll('#proxy-table tbody tr[data-id]').length === 1"),
                  "UI 新增代理后表格 1 行")
            check("10.0.0.1:8080" in (js("document.querySelector('#proxy-table tbody').innerText") or ""),
                  "表格显示代理地址")

            js("document.getElementById('btn-proxy-import').click()")
            js("""(() => {
                document.getElementById('pxi-text').value = '10.0.0.2:2222\\nsocks5://u1:p1@10.0.0.3:1080\\nnot-a-proxy';
                document.getElementById('pxi-submit').click();
            })()""")
            check(wait_for("document.querySelectorAll('#proxy-table tbody tr[data-id]').length === 3"),
                  "批量导入 2 条（无效行跳过）")
            lib = _req(f"{base}/api/proxies")[1]["proxies"]
            socks = next((p for p in lib if p["protocol"] == "socks5"), None)
            first = next((p for p in lib if p["name"] == "UI 代理"), None)
            check(socks is not None and socks["username"] == "u1", "导入的 socks5 代理带认证落盘")

            # 编辑
            js(f"document.querySelector('#proxy-table button[data-act=\"edit\"][data-id=\"{first['id']}\"]').click()")
            check(js("document.getElementById('px-host').value") == "10.0.0.1", "编辑模态框回填")
            js("document.getElementById('px-name').value = 'UI 代理-改'; document.getElementById('px-submit').click()")
            check(wait_for("document.querySelector('#proxy-table tbody').innerText.includes('UI 代理-改')"),
                  "编辑代理名称生效")

            # 使用 → 写入当前环境并保存
            js(f"document.querySelector('#proxy-table button[data-act=\"use\"][data-id=\"{socks['id']}\"]').click()")
            deadline = time.time() + 10
            fp_proxy = {}
            while time.time() < deadline:
                fp_proxy = st.get(first_pid).fingerprint.to_dict().get("proxy") or {}
                if fp_proxy.get("server"):
                    break
                time.sleep(0.25)
            check(fp_proxy.get("server") == "socks5://10.0.0.3:1080" and fp_proxy.get("username") == "u1"
                  and fp_proxy.get("password") == "p1", "「使用」把代理写入当前环境并保存", str(fp_proxy))

            # 测试（离线环境下会失败，但最近测试状态必须更新）
            js(f"document.querySelector('#proxy-table button[data-act=\"test\"][data-id=\"{first['id']}\"]').click()")
            check(wait_for(f"!document.querySelector('#proxy-table tr[data-id=\"{first['id']}\"]').innerText.includes('未测试')",
                           timeout=25), "测试按钮更新最近测试状态")

            # 删除
            js(f"document.querySelector('#proxy-table button[data-act=\"remove\"][data-id=\"{first['id']}\"]').click()")
            check(wait_for("document.querySelectorAll('#proxy-table tbody tr[data-id]').length === 2"), "删除代理")

            # ================= 编辑器：代理选择器 =================
            view("profiles")
            js("document.querySelector('.tab[data-tab=\"network\"]').click()")
            check(js("document.querySelectorAll('#proxy-picker option').length") == 3, "代理选择器列出代理库（2 条 + 空项）")
            check(js("document.getElementById('proxy-picker').value") == socks["id"], "代理选择器自动选中当前代理")
            other = next(p for p in lib if p["host"] == "10.0.0.2")
            js(f"document.getElementById('proxy-picker').value = '{other['id']}'; document.getElementById('btn-proxy-pick').click()")
            check(wait_for("document.getElementById('f-proxy_server').value === 'http://10.0.0.2:2222'"),
                  "选择器「填入」写入代理字段")
            js("document.getElementById('btn-proxy-clear').click()")
            check(js("document.getElementById('f-proxy_server').value") == "", "「清空代理」清空字段")
            js("state.dirty = false")

            # ================= 扩展 =================
            view("extensions")
            check(bool(wait_for("document.querySelector('#ext-table tbody').innerText.includes('还没有导入扩展')")),
                  "扩展视图打开，初始为空")
            js(f"document.getElementById('ext-path').value = {json.dumps(str(ext_src))};"
               " document.getElementById('btn-ext-import').click()")
            check(wait_for("document.querySelectorAll('#ext-table tbody tr[data-id]').length === 1"), "UI 导入扩展")
            check("1.2.3" in (js("document.querySelector('#ext-table tbody').innerText") or ""), "扩展表显示版本")
            eid = js("document.querySelector('#ext-table tbody tr[data-id]').dataset.id")

            view("profiles")
            js("document.querySelector('.tab[data-tab=\"extras\"]').click()")
            check(js(f"!!document.querySelector('#ext-picker input[data-ext=\"{eid}\"]')"), "编辑器扩展勾选列表")
            js(f"document.querySelector('#ext-picker input[data-ext=\"{eid}\"]').checked = true;"
               " document.getElementById('btn-ext-bind').click()")
            deadline = time.time() + 10
            while time.time() < deadline and st.get(first_pid).extension_ids != [eid]:
                time.sleep(0.25)
            check(st.get(first_pid).extension_ids == [eid], "保存扩展绑定落盘")

            view("extensions")
            check(wait_for(f"document.querySelector('#ext-table tr[data-id=\"{eid}\"]').children[3].textContent.trim() === '1'"),
                  "扩展表显示已绑定环境数")
            js(f"document.querySelector('#ext-table button[data-act=\"remove\"][data-id=\"{eid}\"]').click()")
            check(wait_for("document.querySelectorAll('#ext-table tbody tr[data-id]').length === 0"), "UI 删除扩展")
            check(st.get(first_pid).extension_ids == [], "删除扩展后环境自动解绑")

            # ================= 备份 =================
            view("backups")
            check(bool(wait_for("document.querySelector('#backup-table tbody').innerText.includes('还没有备份')")),
                  "备份视图打开，初始为空")
            check(js("document.querySelectorAll('#backup-profiles input[data-pid]').length") == 3, "导出勾选列出全部环境")
            js("document.getElementById('btn-backup-export').click()")
            check(wait_for("document.querySelectorAll('#backup-table tbody tr:not(:has(.empty-row))').length === 1"),
                  "UI 导出全部环境备份")
            check("已导出到" in (js("document.getElementById('backup-status').textContent") or ""), "导出状态显示路径")
            # 只导出一个环境
            js("document.getElementById('backup-all').click()")
            wait_for("!document.querySelector('#backup-profiles input[data-pid]').disabled")
            js(f"""(() => {{
                for (const cb of document.querySelectorAll('#backup-profiles input[data-pid]')) cb.checked = cb.dataset.pid === '{first_pid}';
            }})()""")
            time.sleep(1.1)  # 备份文件名精确到秒
            js("document.getElementById('btn-backup-export').click()")
            check(wait_for("document.querySelectorAll('#backup-table tbody tr:not(:has(.empty-row))').length === 2"),
                  "UI 按环境导出备份")
            backups = _req(f"{base}/api/backups")[1]["backups"]
            check(len(backups) == 2 and len(backups[0]["profiles"]) == 1 and backups[0]["profiles"][0]["id"] == first_pid,
                  "按环境导出只含选中的环境")
            before = len(st.list())
            js("document.querySelector('#backup-table button[data-act=\"import\"]').click()")
            deadline = time.time() + 10
            while time.time() < deadline and len(st.list()) == before:
                time.sleep(0.25)
            check(len(st.list()) == before + 1, "UI 从备份导入环境", f"{before} -> {len(st.list())}")
            check(wait_for(f"document.querySelectorAll('.pitem').length === {before + 1}"), "导入后环境列表刷新")
            js("document.querySelector('#backup-table button[data-act=\"remove\"]').click()")
            check(wait_for("document.querySelectorAll('#backup-table tbody tr:not(:has(.empty-row))').length === 1"),
                  "UI 删除备份")

            # ================= 存储 =================
            view("storage")
            check(bool(wait_for("document.getElementById('storage-summary').textContent.includes('总占用')")), "存储概览渲染")
            n_profiles = len(st.list())
            check(rows("storage-table") == n_profiles, "存储表每个环境一行", f"{rows('storage-table')} vs {n_profiles}")
            # 真实 Chrome 布局：chrome-profile/Default/Cache 与顶层 GrShaderCache；Cookies 等不能被清
            cp = st.chrome_profile_dir(first_pid)
            top_cache = cp / "Default" / "Cache" / "Cache_Data"
            shader = cp / "GrShaderCache"
            keep_file = cp / "Default" / "Network" / "Cookies"
            for d in (top_cache, shader, keep_file.parent):
                d.mkdir(parents=True, exist_ok=True)
            (top_cache / "blob.bin").write_bytes(b"x" * 4096)
            (shader / "s.bin").write_bytes(b"y" * 1024)
            keep_file.write_bytes(b"cookie-db")
            js(f"document.querySelector('#storage-table button[data-act=\"clear\"][data-id=\"{first_pid}\"]').click()")
            check(wait_for("document.getElementById('toast').textContent.includes('已清理')"), "单环境清缓存")
            check(not top_cache.exists() and not shader.exists(), "Default/Cache 与 GrShaderCache 被清理")
            check(keep_file.exists(), "Cookie 数据库不受影响")

            # ================= 回收站 =================
            view("profiles")
            js(f"selectProfile('{first_pid}')", wait=True)
            n_before = js("document.querySelectorAll('.pitem').length")
            js("document.getElementById('btn-trash').click()")
            check(wait_for(f"document.querySelectorAll('.pitem').length === {n_before - 1}"
                           " && document.getElementById('editor').classList.contains('hidden')"),
                  "编辑器「移入回收站」")
            check(st.get(first_pid) is None, "环境已移出 profiles 目录")
            view("trash")
            check(wait_for(f"!!document.querySelector('#trash-table tr[data-id=\"{first_pid}\"]')"), "回收站列出该环境")
            js(f"document.querySelector('#trash-table button[data-act=\"restore\"][data-id=\"{first_pid}\"]').click()")
            check(wait_for("document.querySelector('#trash-table tbody').innerText.includes('回收站是空的')"), "UI 还原")
            check(st.get(first_pid) is not None, "还原后环境回到 profiles 目录")
            check(wait_for(f"document.querySelectorAll('.pitem').length === {n_before}"), "还原后环境列表刷新")

            _req(f"{base}/api/profiles/{first_pid}/trash", "POST", {})
            js("document.getElementById('btn-trash-refresh').click()")
            check(wait_for(f"!!document.querySelector('#trash-table tr[data-id=\"{first_pid}\"]')"), "刷新回收站")
            js("document.getElementById('trash-days').value = '1'; document.getElementById('btn-trash-purge').click()")
            check(wait_for("document.getElementById('toast').textContent.includes('已清理 0 项')"), "按保留期清理不误删新条目")
            js(f"document.querySelector('#trash-table button[data-act=\"purge\"][data-id=\"{first_pid}\"]').click()")
            check(wait_for("document.querySelector('#trash-table tbody').innerText.includes('回收站是空的')"), "UI 彻底删除")
            check(not (st.trash_dir / first_pid).exists(), "彻底删除后目录已移除")

            # ================= Cookie（需要真实运行的环境） =================
            view("profiles")
            launched_pid = st.list()[0].id
            code, body = _req(f"{base}/api/profiles/{launched_pid}/launch", "POST", {})
            check(code == 200, "启动环境用于 Cookie 测试", body.get("error", ""))
            js(f"selectProfile('{launched_pid}')", wait=True)
            js("document.querySelector('.tab[data-tab=\"extras\"]').click()")
            n = js("importCookiesText(JSON.stringify({cookies: [{name: 'ob_ui', value: '42', domain: 'example.com', path: '/'},"
                   " {bogus: true}]}))", wait=True)
            check(n == 1, "导入 Cookie（无效条目跳过）", f"n={n}")
            check("已导入 1 条" in (js("document.getElementById('cookie-status').textContent") or ""), "导入状态显示")
            js("document.getElementById('btn-cookie-export').click()")
            check(wait_for("document.getElementById('cookie-status').textContent.includes('已导出')"), "导出 Cookie")
            exported = js("(state.lastCookieExport && state.lastCookieExport.cookies || []).map(c => c.name + '=' + c.value)") or []
            check("ob_ui=42" in exported, "导出内容包含刚导入的 Cookie", str(exported)[:120])
            _req(f"{base}/api/profiles/{launched_pid}/close", "POST", {})
            launched_pid = None
            js("document.getElementById('btn-cookie-export').click()")
            check(wait_for("document.getElementById('toast').className.includes('bad')"), "环境未运行时导出给出错误提示")
        finally:
            try:
                inst.close()
            except Exception:
                pass
            if launched_pid:
                try:
                    sm.close(launched_pid)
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
