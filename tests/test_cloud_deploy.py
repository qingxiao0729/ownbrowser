"""云端部署四项能力全面测试：
1) Linux 平台兼容（chrome/chromium 扫描、单二进制 ELF 原生开关 mmap、tar.gz 安装与 Tar-Slip 防护、Linux 启动参数）
2) 云端显示模式（resolve_headless_mode 优先级 + 真实 fc150 --headless=new 启动与 probe）
3) 公网/内网访问鉴权（Bearer / X-OB-Token / Basic / HttpOnly Cookie / 限流 / 未授权精简 health + 真实浏览器登录 UI）
4) Docker 与云端部署文件完整性与 LF 换行符校验
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob import cloud
from ob import kernel as kernel_mod
from ob.auth import AuthManager
from ob.kernels_manager import KernelManager
from ob.launcher import BrowserInstance, find_chrome
from ob.models import Profile
from ob.paths import TempDir
from ob.server import create_server
from ob.session import SessionManager
from ob.store import ProfileStore

OK = True
ROOT = Path(__file__).resolve().parent.parent


def check(cond, label, detail=""):
    global OK
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
    OK = OK and bool(cond)


def _req(url, method="GET", payload=None, headers=None):
    hdrs = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            ctype = r.headers.get("Content-Type", "")
            body = json.loads(raw.decode("utf-8")) if "application/json" in ctype else raw.decode("utf-8", errors="ignore")
            return r.status, body, dict(r.headers.items())
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            body = raw.decode("utf-8", errors="ignore")
        return e.code, body, dict(e.headers.items())


def suite_linux_compat(td: Path):
    print("\n--- Suite 1: Linux 平台兼容 ---")
    # 1. iter_kernel_executables posix scan
    linux_k = td / "linux-kernels" / "fc150"
    (linux_k / "locales").mkdir(parents=True)
    (linux_k / "chrome").write_bytes(
        b"\x7fELF"
        b"fingerprint-platform\x00"
        b"fingerprint-hardware-concurrency\x00"
        b"disable-spoofing\x00"
        b"fingerprint-brand\x00"
    )
    (linux_k / "chrome_crashpad_handler").write_bytes(b"\x7fELFhandler")
    (linux_k / "locales" / "chrome").write_bytes(b"ignored")

    found_posix = kernel_mod.iter_kernel_executables(td / "linux-kernels", platform_name="posix")
    check(
        len(found_posix) == 1 and found_posix[0].name == "chrome",
        "POSIX 扫描找到 chrome 并忽略 locales/ 与 crashpad_handler",
        str([str(p) for p in found_posix]),
    )

    # 2. 单二进制 ELF 原生开关扫描（无相邻 chrome.dll）
    switches = kernel_mod.scan_native_switches(str(linux_k / "chrome"))
    check(
        "fingerprint-platform" in switches and "disable-spoofing" in switches and kernel_mod.path_has_native_switches(str(linux_k / "chrome")),
        "单二进制 ELF（无 chrome.dll）正确识别原生指纹开关",
        str(switches),
    )

    # 3. 真实 Windows 内核仍正常识别
    real_exe = find_chrome()
    check(
        Path(real_exe).is_file() and kernel_mod.describe_kernel(real_exe).native,
        "真实内置 Windows 内核原生开关识别正常",
        real_exe,
    )

    # 4. tar.gz 内核归档安装 + Tar-Slip 拒绝
    kdir = td / "km-root"
    km = KernelManager(td / "km-vault", kernels_dir=kdir)

    good_tar = td / "fc150-linux.tar.gz"
    with tarfile.open(good_tar, "w:gz") as tf:
        payload = (
            b"\x7fELFfingerprint-platform\x00fingerprint-hardware-concurrency\x00disable-spoofing\x00"
        )
        ti = tarfile.TarInfo("chromium-linux/chrome")
        ti.size = len(payload)
        ti.mode = 0o755
        tf.addfile(ti, io.BytesIO(payload))
    sha = hashlib.sha256(good_tar.read_bytes()).hexdigest()
    item = km.install(str(good_tar), name="linux-fc", expected_sha256=sha)
    check(item["label"] == "linux-fc" and item["native"] is True, "安装 .tar.gz Linux 内核并校验 SHA-256 成功")

    evil_tar = td / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tf:
        data = b"pwn"
        ti = tarfile.TarInfo("../escape.txt")
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    rejected = False
    try:
        km.install(str(evil_tar), name="evil")
    except ValueError:
        rejected = True
    check(rejected and not (kdir / "evil").exists(), "Tar-Slip 恶意路径归档被拒绝且已回滚目录")

    # 5. build_args Linux 模式
    old_disp = os.environ.pop("DISPLAY", None)
    old_ob_disp = os.environ.pop("OB_DISPLAY", None)
    old_extra = os.environ.get("OB_EXTRA_CHROME_ARGS")
    os.environ["OB_EXTRA_CHROME_ARGS"] = "--disable-gpu-sandbox --lang=en-US"
    try:
        prof = Profile(name="linux-args-test")
        inst = BrowserInstance(prof, real_exe, td / "ud-args")
        args = inst.build_args(platform_name="linux")
        check("--disable-dev-shm-usage" in args, "Linux 参数自动添加 --disable-dev-shm-usage")
        check("--disable-setuid-sandbox" in args, "Linux 参数自动添加 --disable-setuid-sandbox")
        check("--headless=new" in args, "Linux 无 DISPLAY 自动添加 --headless=new", inst.headless_reason)
        check("--disable-gpu-sandbox" in args, "OB_EXTRA_CHROME_ARGS 正确注入")
    finally:
        if old_disp is not None:
            os.environ["DISPLAY"] = old_disp
        if old_ob_disp is not None:
            os.environ["OB_DISPLAY"] = old_ob_disp
        if old_extra is None:
            os.environ.pop("OB_EXTRA_CHROME_ARGS", None)
        else:
            os.environ["OB_EXTRA_CHROME_ARGS"] = old_extra


def suite_headless_display(td: Path):
    print("\n--- Suite 2: 云端显示模式与真实 --headless=new ---")
    # 优先级矩阵
    hl, reason = cloud.resolve_headless_mode("off", override="new", env={"OB_HEADLESS": "off"}, platform_name="win32")
    check(hl is True and reason.startswith("override:"), "override 优先级高于 profile 与 env", reason)

    hl, reason = cloud.resolve_headless_mode("new", override=None, env={"OB_HEADLESS": "off"}, platform_name="win32")
    check(hl is True and reason.startswith("profile:"), "profile 优先级高于 env", reason)

    hl, reason = cloud.resolve_headless_mode("auto", override=None, env={"OB_HEADLESS": "new"}, platform_name="win32")
    check(hl is True and reason.startswith("env:"), "OB_HEADLESS 优先级高于平台自动检测", reason)

    hl, reason = cloud.resolve_headless_mode("auto", override=None, env={}, platform_name="linux")
    check(hl is True and reason == "auto:no-display", "Linux 无 DISPLAY 自动无头", reason)

    hl, reason = cloud.resolve_headless_mode("auto", override=None, env={"DISPLAY": ":99"}, platform_name="linux")
    check(hl is False and reason == "auto:display", "Linux 有 DISPLAY=:99 自动有头", reason)

    # 真实 fc150 --headless=new 启动与探测
    st = ProfileStore(td / "hl-profiles")
    sm = SessionManager(st)
    prof = Profile(name="headless-smoke")
    prof.fingerprint.headless = "new"
    prof.fingerprint.timezone = "America/New_York"
    prof.fingerprint.language = "en-US"
    st.save(prof)
    try:
        status = sm.launch(prof.id, url="about:blank", connect=True, headless="new")
        check(status["running"] is True and status["headless"] is True, "真实内核 --headless=new 启动成功", status.get("headless_reason", ""))
        probe = sm.probe(prof.id)
        check(bool(probe.get("userAgent")) and probe.get("timezone") == "America/New_York", "无头模式下 CDP 指纹探测生效", f"tz={probe.get('timezone')}")
    finally:
        sm.close_all()


def suite_auth_and_ui(td: Path):
    print("\n--- Suite 3: 访问鉴权与登录 UI ---")
    # 1. 回环无凭据关闭；非回环无凭据自动生成令牌
    a_local = AuthManager.from_env_and_args(host="127.0.0.1", env={})
    check(a_local.enabled is False, "127.0.0.1 无凭据时默认关闭鉴权")

    a_pub = AuthManager.from_env_and_args(host="0.0.0.0", env={})
    check(a_pub.enabled is True and a_pub.config.auto_generated and len(a_pub.config.token) >= 24,
          "0.0.0.0 无凭据时自动生成随机令牌并启用鉴权")

    a_insecure = AuthManager.from_env_and_args(host="0.0.0.0", allow_insecure_no_auth=True, env={})
    check(a_insecure.enabled is False, "--allow-insecure-no-auth 显式允许无鉴权")

    # 2. 启动受保护服务器
    st = ProfileStore(td / "auth-profiles")
    sm = SessionManager(st)
    token = "ob-test-token-1234567890abcdef"
    user, pwd = "ops", "s3cr3t-pass!"
    auth = AuthManager.from_env_and_args(host="0.0.0.0", token=token, username=user, password=pwd, env={})

    old_novnc = os.environ.get("OB_NOVNC_URL")
    os.environ["OB_NOVNC_URL"] = "http://127.0.0.1:6080/vnc.html"
    srv = create_server(st, sm, host="127.0.0.1", port=0, auth=auth)
    host, port = srv.server_address[:2]
    base = f"http://{host}:{port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    ui_inst = None
    try:
        # 未授权
        code, body, _hdrs = _req(f"{base}/api/profiles")
        check(code == 401 and body.get("authRequired") is True, "未授权 GET /api/profiles 返回 401")

        code, body, hdrs = _req(f"{base}/api/health")
        check(
            code == 200 and body.get("authEnabled") is True and body.get("authenticated") is False
            and "profiles_dir" not in body and "chrome" not in body,
            "未授权 GET /api/health 返回精简信息且不泄露路径",
        )
        hdrs_lower = {k.lower(): v for k, v in hdrs.items()}
        check(
            hdrs_lower.get("x-content-type-options") == "nosniff" and hdrs_lower.get("x-frame-options") == "SAMEORIGIN",
            "响应包含安全头 nosniff 与 SAMEORIGIN",
        )

        # 静态资源放行以便渲染登录弹窗
        code, html, _ = _req(f"{base}/")
        check(code == 200 and "auth-modal" in html and "f-headless" in html, "首页静态资源可访问且含登录框与 headless 控件")

        # Bearer / X-OB-Token / Basic
        code, body, _ = _req(f"{base}/api/profiles", headers={"Authorization": f"Bearer {token}"})
        check(code == 200 and isinstance(body.get("profiles"), list), "Bearer Token 鉴权通过")

        code, body, _ = _req(f"{base}/api/health", headers={"X-OB-Token": token})
        check(code == 200 and body.get("authenticated") is True and body.get("cloud", {}).get("novncUrl") == "http://127.0.0.1:6080/vnc.html",
              "X-OB-Token 鉴权通过且返回完整 cloud/novncUrl")

        b64 = base64.b64encode(f"{user}:{pwd}".encode("utf-8")).decode("ascii")
        code, body, _ = _req(f"{base}/api/profiles", headers={"Authorization": f"Basic {b64}"})
        check(code == 200, "Basic Auth 鉴权通过")

        # Login -> Cookie -> Logout
        code, _, _ = _req(f"{base}/api/auth/login", "POST", {"token": "wrong"})
        check(code == 401, "错误凭据登录返回 401")

        code, body, hdrs = _req(f"{base}/api/auth/login", "POST", {"token": token})
        set_cookie = {k.lower(): v for k, v in hdrs.items()}.get("set-cookie", "")
        cookie_pair = set_cookie.split(";", 1)[0]
        check(code == 200 and "ob_session=" in cookie_pair and "HttpOnly" in set_cookie, "正确令牌登录返回 HttpOnly Session Cookie")

        code, _, _ = _req(f"{base}/api/profiles", headers={"Cookie": cookie_pair})
        check(code == 200, "携带 Session Cookie 访问受保护接口返回 200")

        code, _, _ = _req(f"{base}/api/auth/logout", "POST", {}, headers={"Cookie": cookie_pair})
        check(code == 200, "登出接口返回 200")

        # 限流测试（连续 10 次失败后返回 429）
        for _ in range(10):
            _req(f"{base}/api/auth/login", "POST", {"token": "bad-attempt"})
        code, _, _ = _req(f"{base}/api/auth/login", "POST", {"token": "bad-attempt"})
        check(code == 429, "连续失败超过上限触发 429 限流")
        # 清空测试 IP 计数以便后面 UI 登录
        auth.clear_failures("127.0.0.1")

        # 3. 真实浏览器 UI 登录流程 + noVNC 链接 + headless 表单保存
        ui_prof = Profile(name="ui-auth-driver")
        ui_prof.fingerprint.start_url = base
        ui_inst = BrowserInstance(ui_prof, find_chrome(), td / "ui-auth-ud", headless="new")
        ui_inst.launch(connect=True)
        cdp = ui_inst.cdp
        cdp.send("Page.enable")
        cdp.send("Runtime.enable")
        time.sleep(0.8)

        modal_visible = cdp.evaluate(
            "!document.getElementById('auth-modal').classList.contains('hidden')"
        )
        check(modal_visible is True, "未登录访问控制台自动弹出 #auth-modal")

        # 提交登录表单
        cdp.evaluate(f"""(() => {{
            document.getElementById('auth-token-input').value = {json.dumps(token)};
            document.getElementById('btn-auth-submit').click();
            return true;
        }})()""")
        deadline = time.time() + 8.0
        logged_in = False
        while time.time() < deadline:
            logged_in = bool(cdp.evaluate(
                "document.getElementById('auth-modal').classList.contains('hidden') "
                "&& !document.getElementById('btn-top-logout').classList.contains('hidden') "
                "&& document.querySelectorAll('#profile-list .pitem').length >= 1"
            ))
            if logged_in:
                break
            time.sleep(0.2)
        check(logged_in, "UI 登录成功后弹窗关闭、显示退出按钮并加载环境列表")

        novnc_ok = bool(cdp.evaluate(
            "!document.getElementById('btn-top-novnc').classList.contains('hidden') "
            "&& document.getElementById('btn-top-novnc').href.includes(':6080/vnc.html')"
        ))
        check(novnc_ok, "配置 OB_NOVNC_URL 后顶栏显示「远程桌面」入口")

        # 测试 #f-headless 下拉框存在且可保存
        cdp.evaluate("document.querySelector('.tab[data-tab=\"kernel\"]').click()")
        has_hl = bool(cdp.evaluate("!!document.getElementById('f-headless')"))
        check(has_hl, "内核指纹页包含 #f-headless 显示模式选择框")
    finally:
        if ui_inst:
            ui_inst.close()
        srv.shutdown()
        srv.server_close()
        srv.app_state.shutdown()
        sm.close_all()
        if old_novnc is None:
            os.environ.pop("OB_NOVNC_URL", None)
        else:
            os.environ["OB_NOVNC_URL"] = old_novnc


def suite_deploy_files():
    print("\n--- Suite 4: Docker 与云端部署文件检查 ---")
    required = [
        ".gitattributes",
        ".dockerignore",
        "Dockerfile",
        "docker-compose.yml",
        "deploy/entrypoint.sh",
        "deploy/.env.example",
        "deploy/Caddyfile",
        "deploy/ownbrowser.service",
        "docs/CLOUD_DEPLOY.md",
    ]
    missing = [rel for rel in required if not (ROOT / rel).is_file()]
    check(not missing, "全部部署文件存在", str(missing) if missing else f"{len(required)} files")

    lf_files = ["deploy/entrypoint.sh", "Dockerfile", "deploy/Caddyfile", "deploy/ownbrowser.service"]
    crlf = [rel for rel in lf_files if b"\r" in (ROOT / rel).read_bytes()]
    check(not crlf, "Linux 脚本与配置均为 LF 换行（无 CRLF）", str(crlf) if crlf else "all LF")

    df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    check("HEALTHCHECK" in df and "entrypoint.sh" in df and "xvfb" in df and "novnc" in df,
          "Dockerfile 包含 Xvfb / noVNC / entrypoint / HEALTHCHECK")

    dc = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    check('shm_size: "1gb"' in dc and "OB_AUTH_TOKEN" in dc and "caddy:" in dc,
          "docker-compose.yml 包含 shm_size / 鉴权变量 / 可选 Caddy HTTPS profile")

    zh = json.loads((ROOT / "static" / "locales" / "zh-CN.json").read_text(encoding="utf-8"))
    en = json.loads((ROOT / "static" / "locales" / "en-US.json").read_text(encoding="utf-8"))
    check(set(zh.keys()) == set(en.keys()) and "auth.title" in zh and "btn.novnc" in zh,
          "zh-CN / en-US 语言包键完全对齐并含新云端键", f"keys={len(zh)}")


def main() -> int:
    with TempDir(prefix="ob-cloud-test-") as td:
        td = Path(td)
        suite_linux_compat(td)
        suite_headless_display(td)
        suite_auth_and_ui(td)
        suite_deploy_files()
    print("\n" + ("ALL CLOUD DEPLOY TESTS PASSED" if OK else "SOME CLOUD DEPLOY TESTS FAILED"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
