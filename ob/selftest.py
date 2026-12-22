"""自检：开一个临时 profile，真实拉起浏览器，验证指纹与 API。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from .inject import FINGERPRINT_PROBE_JS
from .launcher import find_chrome
from .models import Fingerprint, Profile, ScreenSpec, WebGLSpec, WindowSpec
from .paths import TempDir
from .server import create_server
from .session import SessionManager
from .store import ProfileStore


def _ok(cond: bool, label: str, detail: str = "") -> bool:
    mark = "PASS" if cond else "FAIL"
    line = f"[{mark}] {label}"
    if detail:
        line += f"  — {detail}"
    print(line)
    return cond


def _http_json(url: str, method: str = "GET", payload=None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def test_models(verbose: bool = True) -> bool:
    ok = True
    fp = Fingerprint.from_dict({"timezone": "Asia/Tokyo", "screen": {"width": 1280, "height": 720}, "languages": "ja-JP,ja"})
    ok &= _ok(fp.timezone == "Asia/Tokyo", "模型：部分覆盖")
    ok &= _ok(fp.screen.width == 1280 and fp.screen.height == 720, "模型：嵌套覆盖")
    ok &= _ok(fp.languages == ["ja-JP", "ja"], "模型：字符串转数组")
    ok &= _ok(fp.hardware_concurrency == 8, "模型：默认值保留")

    from .randomize import random_fingerprint
    a = random_fingerprint(seed=1)
    b = random_fingerprint(seed=1)
    c = random_fingerprint(seed=2)
    ok &= _ok(a.to_dict() == b.to_dict(), "随机：同种子一致")
    ok &= _ok(a.to_dict() != c.to_dict(), "随机：不同种子不同")
    ok &= _ok(a.screen.avail_height_offset < a.screen.height, "随机：screen availHeight 自洽")
    ok &= _ok(a.window.width <= a.screen.width and a.window.height <= a.screen.height, "随机：窗口不超出屏幕")
    return ok


def test_store(verbose: bool = True) -> bool:
    ok = True
    with TempDir() as td:
        st = ProfileStore(td)
        p = Profile(name="t1", tags=["a"])
        st.save(p)
        ok &= _ok(st.exists(p.id), "存储：写入")
        q = st.get(p.id)
        ok &= _ok(q is not None and q.name == "t1" and q.tags == ["a"], "存储：读回")
        d = st.duplicate(p.id, "t1-copy")
        ok &= _ok(d.id != p.id and d.name == "t1-copy", "存储：复制是新 id")
        ok &= _ok(len(st.list()) == 2, "存储：列表数量")
        ok &= _ok(st.delete(p.id), "存储：删除")
        ok &= _ok(not st.exists(p.id), "存储：删除后不存在")
        try:
            st.get("../../evil")
            ok &= _ok(False, "存储：非法 id 防护")
        except ValueError:
            ok &= _ok(True, "存储：非法 id 防护")
    return ok


def test_http(verbose: bool = True) -> bool:
    ok = True
    with TempDir() as td:
        st = ProfileStore(td)
        sm = SessionManager(st, chrome_exe=None)
        srv = create_server(st, sm, host="127.0.0.1", port=0)
        host, port = srv.server_address[:2]
        base = f"http://{host}:{port}"
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            h = _http_json(f"{base}/api/health")
            ok &= _ok(h.get("ok") is True, "HTTP：health")
            profs = _http_json(f"{base}/api/profiles")["profiles"]
            ok &= _ok(len(profs) == 3, "HTTP：种子 profile=3", f"got {len(profs)}")
            # 新建
            r = _http_json(f"{base}/api/profiles", "POST", {"name": "api-new"})
            pid = r["profile"]["id"]
            ok &= _ok(r["ok"] and r["profile"]["name"] == "api-new", "HTTP：新建 profile")
            # 改
            r = _http_json(f"{base}/api/profiles/{pid}", "PUT", {"notes": "hello", "fingerprint": {"timezone": "Europe/Paris"}})
            ok &= _ok(r["profile"]["fingerprint"]["timezone"] == "Europe/Paris", "HTTP：PUT 更新指纹")
            # 复制
            r = _http_json(f"{base}/api/profiles/{pid}/duplicate", "POST", {"name": "api-copy"})
            cid = r["profile"]["id"]
            ok &= _ok(cid != pid, "HTTP：复制")
            # 生成
            r = _http_json(f"{base}/api/fingerprint/generate", "POST", {})
            ok &= _ok("user_agent" in r["fingerprint"], "HTTP：生成随机指纹")
            # 删
            r = _http_json(f"{base}/api/profiles/{cid}", "DELETE")
            ok &= _ok(r["ok"] is True, "HTTP：删除")
            # 404
            try:
                _http_json(f"{base}/api/profiles/nope")
                ok &= _ok(False, "HTTP：404")
            except urllib.error.HTTPError as e:
                ok &= _ok(e.code == 404, "HTTP：404")
        finally:
            srv.shutdown()
            srv.server_close()
            sm.close_all()
    return ok


def test_browser(verbose: bool = True) -> bool:
    ok = True
    chrome = find_chrome(prefer="cdp")
    print(f"[INFO] chrome = {chrome}")
    with TempDir() as td:
        st = ProfileStore(td)
        sm = SessionManager(st, chrome_exe=chrome)
        fp = Fingerprint(
            kernel="cdp",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
            ua_platform="Windows", ua_platform_version="10.0.0", platform="Win32",
            language="ja-JP", languages=["ja-JP", "ja", "en-US", "en"],
            timezone="Asia/Tokyo", locale="ja-JP",
            hardware_concurrency=12, device_memory=8,
            screen=ScreenSpec(1600, 900, 40), window=WindowSpec(1280, 760), device_pixel_ratio=1.25,
            webgl=WebGLSpec(vendor="Google Inc. (Intel)", renderer="ANGLE (Intel, Intel(R) UHD Graphics 630 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
            canvas_mode="full", canvas_seed=123456, canvas_strength=2, audio_seed=654321,
        )
        prof = st.save(Profile(name="selftest", fingerprint=fp))
        try:
            status = sm.launch(prof.id, url="data:text/html,<html><body>ob test</body></html>")
            ok &= _ok(status.get("running") is True, "浏览器：启动成功", f"port={status.get('debug_port')}")
            probe = sm.probe(prof.id)
            ok &= _ok(probe.get("userAgent") == fp.user_agent, "指纹：userAgent", str(probe.get("userAgent"))[:70])
            ok &= _ok(probe.get("platform") == fp.platform, "指纹：platform", str(probe.get("platform")))
            ok &= _ok(probe.get("language") == fp.language, "指纹：language", str(probe.get("language")))
            ok &= _ok(probe.get("languages") == fp.languages, "指纹：languages", str(probe.get("languages")))
            ok &= _ok(probe.get("timezone") == fp.timezone, "指纹：timezone", str(probe.get("timezone")))
            ok &= _ok(probe.get("locale") == fp.locale, "指纹：locale", str(probe.get("locale")))
            ok &= _ok(probe.get("webdriver") in (None, False), "指纹：webdriver 已隐藏", repr(probe.get("webdriver")))
            ok &= _ok(probe.get("hardwareConcurrency") == fp.hardware_concurrency, "指纹：hardwareConcurrency", str(probe.get("hardwareConcurrency")))
            ok &= _ok(probe.get("deviceMemory") == fp.device_memory, "指纹：deviceMemory", str(probe.get("deviceMemory")))
            scr = probe.get("screen") or {}
            ok &= _ok(scr.get("width") == 1600 and scr.get("height") == 900, "指纹：screen", str(scr))
            ok &= _ok(scr.get("availHeight") == 860, "指纹：availHeight", str(scr.get("availHeight")))
            ok &= _ok(probe.get("devicePixelRatio") == 1.25, "指纹：devicePixelRatio", str(probe.get("devicePixelRatio")))
            win = probe.get("window") or {}
            ok &= _ok(win.get("outerWidth") == 1280 and win.get("outerHeight") == 760, "指纹：window.outer", str(win))
            gl = probe.get("webgl") or {}
            ok &= _ok(gl.get("vendor") == fp.webgl.vendor, "指纹：webgl.vendor", str(gl.get("vendor")))
            ok &= _ok(gl.get("renderer") == fp.webgl.renderer, "指纹：webgl.renderer", str(gl.get("renderer"))[:80])
            ok &= _ok(bool(probe.get("canvasHash")), "指纹：canvasHash", str(probe.get("canvasHash")))
        finally:
            try:
                sm.close_all()
            except Exception:
                pass
    return ok


def test_fingerprint_stability(verbose: bool = True) -> bool:
    """同一 profile 两次启动，canvas hash 应一致；不同 canvas_seed 应不同。"""
    ok = True
    chrome = find_chrome(prefer="cdp")
    with TempDir() as td:
        st = ProfileStore(td)
        sm = SessionManager(st, chrome_exe=chrome)

        def probe_once(seed: int) -> str:
            fp = Fingerprint(kernel="cdp", canvas_mode="full", canvas_seed=seed, canvas_strength=1)
            prof = st.save(Profile(name=f"s{seed}", fingerprint=fp))
            try:
                sm.launch(prof.id, url="data:text/html,<html><body>x</body></html>")
                return sm.probe(prof.id).get("canvasHash", "")
            finally:
                sm.close(prof.id)

        h1 = probe_once(111)
        h2 = probe_once(111)
        h3 = probe_once(222)
        ok &= _ok(h1 and h1 == h2, "稳定性：同种子 canvas 一致", f"{h1} vs {h2}")
        ok &= _ok(h1 != h3, "稳定性：不同种子 canvas 不同", f"{h1} vs {h3}")
    return ok


def test_api_launch(verbose: bool = True) -> bool:
    """通过 HTTP API 拉起并读取指纹。"""
    ok = True
    chrome = find_chrome(prefer="cdp")
    with TempDir() as td:
        st = ProfileStore(td)
        sm = SessionManager(st, chrome_exe=chrome)
        srv = create_server(st, sm, host="127.0.0.1", port=0)
        host, port = srv.server_address[:2]
        base = f"http://{host}:{port}"
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            r = _http_json(f"{base}/api/profiles", "POST", {"name": "api-launch"})
            pid = r["profile"]["id"]
            r = _http_json(f"{base}/api/profiles/{pid}/launch", "POST", {"url": "data:text/html,<html><body>api launch</body></html>"})
            ok &= _ok(r["ok"] is True and r["status"]["running"] is True, "API：启动 profile")
            r = _http_json(f"{base}/api/profiles/{pid}/probe")
            ok &= _ok(r["probe"].get("userAgent") == r["probe"]["userAgent"] and bool(r["probe"].get("userAgent")), "API：probe 返回 UA",
                      str(r["probe"].get("userAgent"))[:60])
            r = _http_json(f"{base}/api/profiles/{pid}/close", "POST", {})
            ok &= _ok(r.get("closed") is True, "API：关闭 profile")
        finally:
            srv.shutdown()
            srv.server_close()
            sm.close_all()
    return ok


def run_all(chrome_exe: str | None = None, skip_browser: bool = False, verbose: bool = True) -> int:
    results = []
    print("== OwnBrowser selftest ==")
    results.append(("models", test_models(verbose)))
    results.append(("store", test_store(verbose)))
    results.append(("http", test_http(verbose)))
    if not skip_browser:
        results.append(("browser", test_browser(verbose)))
        results.append(("stability", test_fingerprint_stability(verbose)))
        results.append(("api-launch", test_api_launch(verbose)))
    print("\n== 汇总 ==")
    bad = 0
    for name, ok in results:
        print(f"  {name:<12} {'PASS' if ok else 'FAIL'}")
        if not ok:
            bad += 1
    print(f"\n{'全部通过' if bad == 0 else f'{bad} 项失败'}")
    return 0 if bad == 0 else 1
