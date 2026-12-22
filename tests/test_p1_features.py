"""P1 三大功能测试：窗口同步 / 内核管理 / 诊断中心（模块逻辑 + HTTP API + 真实浏览器 UI）。"""

from __future__ import annotations

import hashlib
import json
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob.launcher import BrowserInstance, find_chrome
from ob.models import Profile
from ob.paths import TempDir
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


def main() -> int:
    with TempDir() as td:
        td = Path(td)
        st = ProfileStore(td / "profiles")
        sm = SessionManager(st)
        srv = create_server(st, sm, host="127.0.0.1", port=0)
        host, port = srv.server_address[:2]
        base = f"http://{host}:{port}"
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        ui_inst = None
        launched = []
        try:
            # ================= 1. 内核管理 HTTP =================
            code, body = _req(f"{base}/api/kernels")
            kernels = body.get("kernels") or []
            check(code == 200 and len(kernels) >= 2, "内核列表返回本地内置内核", f"n={len(kernels)}")
            local_native = [k for k in kernels if k.get("source") == "local" and k.get("native")]
            check(len(local_native) >= 2, "扫描到 fc150/fc144 两个原生内核",
                  str([k["label"] for k in local_native]))

            cur = next((k for k in local_native if k.get("active")), local_native[0])
            other = next((k for k in local_native if k["id"] != cur["id"]), None)
            check(other is not None, "存在另一个可切换的原生内核")

            # 切换 + 回滚
            code, body = _req(f"{base}/api/kernels/select", "POST", {"id": other["id"]})
            check(code == 200 and sm.chrome_exe == other["path"], "切换内核实时生效", other["label"])
            check(bool(body.get("previousPath")), "切换后记录 previousPath")
            code, body = _req(f"{base}/api/kernels/rollback", "POST", {})
            check(code == 200 and sm.chrome_exe == cur["path"], "回滚内核恢复上一内核", cur["label"])

            # 校验 SHA-256
            code, body = _req(f"{base}/api/kernels/verify", "POST", {"id": cur["id"]})
            r = body.get("result") or {}
            check(code == 200 and len(r.get("sha256") or "") == 64 and r.get("native"), "校验返回 SHA-256 与原生性")
            code, body = _req(f"{base}/api/kernels/verify", "POST", {"id": cur["id"], "expectedSha256": "0" * 64})
            check(code == 200 and body["result"]["shaMatch"] is False and body["result"]["ok"] is False,
                  "错误 SHA-256 校验报不匹配")

            # 安装/删除临时 zip 内核（使用独立临时 kernels_dir，不污染真实 kernels/）
            real_km = srv.app_state.kernels
            fake_kdir = td / "fake-kernels"
            fake_kdir.mkdir()
            real_km.kernels_dir = fake_kdir
            fake_zip = td / "dummy-kernel.zip"
            with zipfile.ZipFile(fake_zip, "w") as zf:
                zf.writestr("sub/chrome.exe", b"MZ-dummy-chrome")
            zip_sha = hashlib.sha256(fake_zip.read_bytes()).hexdigest()
            code, body = _req(f"{base}/api/kernels/install", "POST",
                              {"path": str(fake_zip), "name": "test-k", "expectedSha256": "deadbeef"})
            check(code == 400, "安装错误 SHA-256 zip 被拒绝")
            code, body = _req(f"{base}/api/kernels/install", "POST",
                              {"path": str(fake_zip), "name": "test-k", "expectedSha256": zip_sha})
            check(code == 201 and body["kernel"]["label"] == "test-k", "安装 zip 内核成功")
            kid = body["kernel"]["id"]
            code, body = _req(f"{base}/api/kernels/{kid}", "DELETE")
            check(code == 200 and body["ok"] and not (fake_kdir / "test-k").exists(), "删除临时本地内核成功")
            # 恢复真实 kernels_dir 供后续 UI 校验
            from ob.paths import kernels_root
            real_km.kernels_dir = kernels_root()

            # ================= 2. 诊断中心 HTTP =================
            # 构造一个模拟崩溃 dump 文件和一个日志错误
            profs = _req(f"{base}/api/profiles")[1]["profiles"]
            p0, p1 = profs[0]["id"], profs[1]["id"]
            dmp_dir = st.chrome_profile_dir(p0) / "Crashpad" / "reports"
            dmp_dir.mkdir(parents=True, exist_ok=True)
            (dmp_dir / "fake-crash.dmp").write_bytes(b"dumpdata")
            logs_dir = st.vault / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            (logs_dir / "test-audit.jsonl").write_text(
                json.dumps({"ts": "2026-12-21T00:00:00Z", "action": "launch", "ok": False, "error": "boom"}) + "\n",
                encoding="utf-8",
            )
            code, diag = _req(f"{base}/api/diagnostics")
            check(code == 200 and diag.get("overallStatus") in ("ok", "warn", "error"), "诊断汇总返回")
            check(diag["crashes"]["totalCrashes"] == 1 and diag["crashes"]["totalErrors"] >= 1,
                  "诊断扫描到崩溃转储与日志错误")
            check(len(diag["storage"]["checks"]) >= 4, "存储健康检查项齐全")
            code, sh = _req(f"{base}/api/diagnostics/storage-health")
            check(code == 200 and "disk" in sh, "storage-health 端点正常")
            code, seh = _req(f"{base}/api/diagnostics/session-health")
            check(code == 200 and seh["kernel"]["exists"], "session-health 端点正常")
            code, ch = _req(f"{base}/api/diagnostics/crashes")
            check(code == 200 and ch["totalCrashes"] == 1, "crashes 端点正常")
            code, cl = _req(f"{base}/api/diagnostics/cleanup-sessions", "POST", {})
            check(code == 200 and "cleaned" in cl, "清理失效会话端点正常")

            # ================= 3. 窗口同步（真实双开浏览器） =================
            for pid in (p0, p1):
                code, body = _req(f"{base}/api/profiles/{pid}/launch", "POST", {"url": "about:blank"})
                check(code == 200, f"启动环境用于窗口同步 ({pid[:6]})", body.get("error", ""))
                if code == 200:
                    launched.append(pid)

            code, ws = _req(f"{base}/api/window-sync/status")
            check(code == 200 and len(ws["running"]) == 2, "窗口同步识别 2 个运行中环境")

            code, tile_res = _req(f"{base}/api/window-sync/tile", "POST", {"cols": 2, "gap": 10})
            check(code == 200 and tile_res["count"] == 2, "平铺 2 个窗口成功", str(tile_res))
            if tile_res["count"] == 2:
                b0, b1 = tile_res["items"][0]["bounds"], tile_res["items"][1]["bounds"]
                check(b0["left"] != b1["left"], "平铺后两个窗口横坐标不同", f"{b0['left']} vs {b1['left']}")

            code, uni_res = _req(f"{base}/api/window-sync/uniform-size", "POST",
                                 {"width": 900, "height": 640, "cascade": True})
            check(code == 200 and uni_res["count"] == 2, "统一尺寸成功")

            target_url = f"{base}/api/health"
            code, vis_res = _req(f"{base}/api/window-sync/visit", "POST", {"url": target_url})
            check(code == 200 and vis_res["count"] == 2, "批量打开 URL 成功")

            code, fr_res = _req(f"{base}/api/window-sync/bring-to-front", "POST", {})
            check(code == 200 and fr_res["count"] == 2, "全部置前成功")

            # 多开一个标签页再测试 close-tabs
            inst0 = sm._instances[p0]
            inst0.cdp.send("Target.createTarget", {"url": "about:blank"})
            time.sleep(0.4)
            code, ct_res = _req(f"{base}/api/window-sync/close-tabs", "POST", {"profileIds": [p0], "keepFirst": True})
            check(code == 200 and ct_res["closed"] >= 1, "关闭多余标签页成功", str(ct_res))

            # 主从实时 URL 同步
            code, st_res = _req(f"{base}/api/window-sync/start", "POST", {"masterId": p0, "slaveIds": [p1]})
            check(code == 200 and st_res["active"] is True, "启动主从实时 URL 同步")
            new_url = f"{base}/api/running"
            sm.navigate(p0, new_url)
            deadline = time.time() + 10
            synced_ok = False
            while time.time() < deadline:
                try:
                    u1 = sm._instances[p1].cdp.evaluate("location.href", await_promise=False)
                    if u1 == new_url:
                        synced_ok = True
                        break
                except Exception:
                    pass
                time.sleep(0.3)
            check(synced_ok, "主控导航后从窗口自动同步 URL")
            code, stop_res = _req(f"{base}/api/window-sync/stop", "POST", {})
            check(code == 200 and stop_res["active"] is False, "停止主从实时同步")

            # ================= 4. 真实浏览器验证 3 个新 UI 视图 =================
            ui_inst = BrowserInstance(Profile(name="ui-p1"), find_chrome(), td / "ui-p1-profile")
            ui_inst.launch(connect=True)
            cdp = ui_inst.cdp
            cdp.send("Page.enable")
            cdp.send("Page.navigate", {"url": base + "/"})

            def js(expr):
                return cdp.evaluate(expr, await_promise=False)

            def wait_for(expr, timeout=15.0):
                end = time.time() + timeout
                last = None
                while time.time() < end:
                    try:
                        last = js(expr)
                        if last:
                            return last
                    except Exception:
                        pass
                    time.sleep(0.25)
                return last

            check(bool(wait_for("document.readyState === 'complete' && document.querySelectorAll('.topnav-btn').length === 12")),
                  "UI 加载且顶部显示 12 个视图按钮")

            # 窗口同步视图
            js("document.querySelector('.topnav-btn[data-view=\"window-sync\"]').click()")
            check(bool(wait_for("!document.getElementById('view-window-sync').classList.contains('hidden')"
                                " && document.querySelectorAll('#ws-table tbody tr[data-id]').length === 2")),
                  "窗口同步视图列出 2 个运行中环境")

            # 内核管理视图
            js("document.querySelector('.topnav-btn[data-view=\"kernels\"]').click()")
            check(bool(wait_for("!document.getElementById('view-kernels').classList.contains('hidden')"
                                " && document.querySelectorAll('#kernel-table tbody tr[data-id]').length >= 2")),
                  "内核管理视图列出本地内置内核")

            # 诊断视图
            js("document.querySelector('.topnav-btn[data-view=\"diagnostics\"]').click()")
            check(bool(wait_for("!document.getElementById('view-diagnostics').classList.contains('hidden')"
                                " && document.querySelectorAll('#diag-checks .diag-item').length >= 4")),
                  "诊断视图渲染健康检查项")
            check(bool(wait_for("document.querySelectorAll('#diag-crashes-table tbody tr').length >= 2")),
                  "诊断视图显示崩溃转储与日志错误")
        finally:
            if ui_inst is not None:
                try:
                    ui_inst.close()
                except Exception:
                    pass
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

    print("\n" + ("P1 全部通过" if OK else "P1 存在失败"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
