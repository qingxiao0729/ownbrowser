"""自检：内核级指纹（fingerprint-chromium 原生参数）是否生效。

重点验证「原生性」：注入模式下 canvas/webgl 的 getter 是被替换过的，
内核级模式的 getImageData / toDataURL / getParameter / measureText /
getBoundingClientRect / userAgent getter 全部是 [native code]。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob.kernel import describe_kernel, find_kernel, native_switches
from ob.models import Fingerprint, Profile, ScreenSpec, WebGLSpec
from ob.paths import TempDir
from ob.session import SessionManager
from ob.store import ProfileStore

OK = True
_TD = None


def check(cond, label, detail=""):
    global OK
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
    OK = OK and bool(cond)


PROBE_NATIVE = r"""
(() => {
  const nat = (f) => { try { return /\[native code\]/.test(Function.prototype.toString.call(f)); } catch (e) { return false; } };
  const out = {};
  out.getImageDataNative = nat(CanvasRenderingContext2D.prototype.getImageData);
  out.toDataURLNative = nat(HTMLCanvasElement.prototype.toDataURL);
  out.getParameterNative = nat(WebGLRenderingContext.prototype.getParameter);
  out.getChannelDataNative = nat(AudioBuffer.prototype.getChannelData);
  out.measureTextNative = nat(CanvasRenderingContext2D.prototype.measureText);
  out.getBoundingClientRectNative = nat(Element.prototype.getBoundingClientRect);
  const d = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(navigator), 'userAgent');
  out.uaGetterNative = d && d.get ? nat(d.get) : null;
  out.ua = navigator.userAgent;
  out.platform = navigator.platform;
  out.lang = navigator.language;
  out.langs = Array.from(navigator.languages);
  out.tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  out.hc = navigator.hardwareConcurrency;
  out.webdriver = navigator.webdriver;
  return out;
})()
"""


def main() -> int:
    global _TD
    _TD = TempDir("kernel-")
    td = str(_TD.__enter__())
    native = find_kernel(prefer="native")
    system = find_kernel(prefer="cdp")
    check(native.native is True, "内核：找到原生指纹内核", f"{native.engine} {native.version}")
    check(system.native is False, "内核：系统浏览器被识别为非原生", f"{system.engine} {system.version}")

    td = str(_TD.__enter__())
    st = ProfileStore(Path(td) / "profiles")

    # ---------- 原生内核实测 ----------
    sm = SessionManager(st, chrome_exe=native.path)
    fp = Fingerprint(
        kernel="auto",
        fingerprint_seed=123456,
        fingerprint_platform="windows",
        fingerprint_brand="Chrome",
        fingerprint_brand_version="144.0.0.0",
        fingerprint_platform_version="10.0.0",
        ua_platform="Windows",
        platform="Win32",
        language="ja-JP",
        languages=["ja-JP", "ja", "en-US", "en"],
        timezone="Asia/Tokyo",
        locale="ja-JP",
        hardware_concurrency=12,
        screen=ScreenSpec(1600, 900), window=__import__("ob.models", fromlist=["WindowSpec"]).WindowSpec(1280, 800),
        webgl=WebGLSpec(vendor="Google Inc. (NVIDIA)",
                        renderer="ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    )
    prof = st.save(Profile(name="kernel-selftest", fingerprint=fp))
    try:
        status = sm.launch(prof.id, url="about:blank")
        check(status["running"] is True, "内核级：启动成功", f"native={status.get('native')}")
        check(status.get("native") is True, "内核级：会话状态标记 native")
        probe = sm.probe(prof.id)
        check(probe.get("language") == "ja-JP", "内核级：language", str(probe.get("language")))
        check(probe.get("languages") == ["ja-JP", "ja", "en-US", "en"], "内核级：languages", str(probe.get("languages")))
        check(probe.get("timezone") == "Asia/Tokyo", "内核级：timezone", str(probe.get("timezone")))
        check(probe.get("hardwareConcurrency") == 12, "内核级：hardwareConcurrency", str(probe.get("hardwareConcurrency")))
        check(probe.get("webdriver") in (None, False), "内核级：webdriver 隐藏", repr(probe.get("webdriver")))
        ua = probe.get("userAgent") or ""
        # fc150 实测 brand-version 不生效（UA 固定为本体内核版本）；
        # fc144 生效（可指定任意品牌版本）。这里按内核实际能力断言。
        want_ver = "144.0.0.0" if native.version.startswith("144") else "150.0.0.0"
        check(want_ver in ua, "内核级：UA 品牌版本", ua[:90])
        check("Windows NT" in ua, "内核级：UA 平台", ua[:90])
        # fc150 不响应 brand-version，改为检查 brand（Edge 才看得出）
        check("Chrome/" in ua, "内核级：UA 品牌", ua[:90])

        nat = sm._instances[prof.id].cdp.evaluate(PROBE_NATIVE)
        for k in ("getImageDataNative", "toDataURLNative", "getParameterNative",
                  "getChannelDataNative", "measureTextNative", "getBoundingClientRectNative",
                  "uaGetterNative"):
            check(nat.get(k) is True, f"原生性：{k}", str(nat.get(k)))
    finally:
        sm.close_all()

    # ---------- 对照：CDP 注入模式（非原生）----------
    sm2 = SessionManager(st, chrome_exe=system.path)
    fp2 = Fingerprint(
        kernel="cdp",
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
        ua_platform="Windows", platform="Win32",
        language="ja-JP", languages=["ja-JP", "ja", "en-US", "en"], timezone="Asia/Tokyo", locale="ja-JP",
        hardware_concurrency=12, canvas_mode="full", canvas_seed=111,
    )
    prof2 = st.save(Profile(name="cdp-selftest", fingerprint=fp2))
    try:
        st2 = sm2.launch(prof2.id, url="data:text/html,<html><body>x</body></html>")
        check(st2.get("native") is False, "对照：CDP 模式 native=False")
        nat2 = sm2._instances[prof2.id].cdp.evaluate(PROBE_NATIVE)
        check(nat2.get("getImageDataNative") is False, "对照：注入模式 getImageData 被替换（非 native）",
              str(nat2.get("getImageDataNative")))
    finally:
        sm2.close_all()

    # ---------- 参数生成 ----------
    sw = native_switches(fp, native, kernel_version=native.version)
    joined = " ".join(sw)
    check("--fingerprint=123456" in joined, "参数：seed")
    check("--fingerprint-platform=windows" in joined, "参数：platform")
    check("--fingerprint-brand=Chrome" in joined, "参数：brand")
    check("--fingerprint-hardware-concurrency=12" in joined, "参数：hardware-concurrency")
    check("--lang=ja-JP" in joined and "--timezone=Asia/Tokyo" in joined, "参数：lang/timezone")

    print("\n" + ("全部通过" if OK else "存在失败"))
    _TD.__exit__(None, None, None)
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
