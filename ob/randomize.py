"""指纹随机生成器：每个 profile 独立一套「自洽」的指纹画像。

自洽规则：
  - UA 里的 OS/版本 ↔ platform / ua_platform / ua_platform_version 对齐
  - screen / window / dpr 派生 window.outer* 与 availHeight
  - hardware_concurrency / device_memory 取常见档位
  - WebGL vendor/renderer 取常见 Intel / NVIDIA / AMD / Apple 组合
  - 种子（canvas/webgl/audio）随机，用于噪声方向
"""

from __future__ import annotations

import copy
import random
from typing import Any

from .models import Fingerprint, ProxySpec, ScreenSpec, WebGLSpec, WindowSpec

# ---------------------------------------------------------------- 资产池
_WIN_UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36 Edg/{major}.0.0.0",
]
_MAC_UAS = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36",
]
_LINUX_UAS = [
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36",
]

_MAJORS = [159, 158, 157]
_LANGS: dict[str, list[str]] = {
    "zh-CN": ["zh-CN", "zh", "en-US", "en"],
    "en-US": ["en-US", "en"],
    "ja-JP": ["ja-JP", "ja", "en-US", "en"],
    "de-DE": ["de-DE", "de", "en-US", "en"],
    "ko-KR": ["ko-KR", "ko", "en-US", "en"],
}
_TZ_OK: dict[str, list[str]] = {
    "zh-CN": ["Asia/Shanghai", "Asia/Chongqing", "Asia/Urumqi"],
    "en-US": ["America/New_York", "America/Chicago", "America/Los_Angeles", "America/Denver"],
    "ja-JP": ["Asia/Tokyo"],
    "de-DE": ["Europe/Berlin", "Europe/Vienna"],
    "ko-KR": ["Asia/Seoul"],
}
_GPUS = [
    ("Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ("Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ("Google Inc. (NVIDIA)", "ANGLE (NVIDIA, NVIDIA GeForce GTX 1660 SUPER Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ("Google Inc. (Intel)", "ANGLE (Intel, Intel(R) UHD Graphics 630 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ("Google Inc. (AMD)", "ANGLE (AMD, AMD Radeon RX 580 Series Direct3D11 vs_5_0 ps_5_0, D3D11)"),
    ("Google Inc. (Apple)", "ANGLE (Apple, Apple M2 Pro, OpenGL 4.1)"),
    ("Google Inc. (Apple)", "ANGLE (Apple, Apple M1, OpenGL 4.1)"),
]
_SCREENS = [
    (1920, 1080, 40), (2560, 1440, 40), (1366, 768, 40),
    (1536, 864, 40), (2880, 1800, 25), (1440, 900, 25),
]
_HC = [4, 8, 12, 16, 24]
_DM = [4, 8, 16]


def _pick_platform() -> tuple[str, str, str, str, str]:
    """返回 (ua 模板, ua_platform, ua_platform_version, js platform, os_key)"""
    os_key = random.choices(["win", "mac", "linux"], weights=[70, 20, 10])[0]
    major = random.choice(_MAJORS)
    if os_key == "win":
        ua = random.choice(_WIN_UAS).format(major=major)
        return ua, "Windows", random.choice(["10.0.0", "15.0.0"]), "Win32", "win"
    if os_key == "mac":
        return random.choice(_MAC_UAS).format(major=major), "macOS", random.choice(["14.5.0", "13.6.0"]), "MacIntel", "mac"
    return random.choice(_LINUX_UAS).format(major=major), "Linux", "6.5.0", "Linux x86_64", "linux"


def random_fingerprint(seed: int | None = None, base: dict[str, Any] | None = None) -> Fingerprint:
    """生成一套自洽指纹；base 给出时保留 base 里为 null 以外的旧值语义（本实现为基础画像）。"""
    if seed is not None:
        random.seed(seed)

    ua, ua_plat, ua_ver, js_plat, os_key = _pick_platform()
    lang = random.choices(list(_LANGS), weights=[70, 20, 4, 4, 2])[0]
    tz = random.choice(_TZ_OK[lang])
    sw, sh, avail_off = random.choice(_SCREENS)

    # 窗口尺寸不超过屏幕，留出 边框/任务栏 的余量
    ww = max(800, min(sw - 120, random.choice([1280, 1366, 1440, 1536, 1600])))
    wh = max(600, min(sh - 140, random.choice([720, 800, 900, 864])))

    vendor, renderer = random.choice(_GPUS)
    fp_brand = 'Chrome' if 'Edg/' not in ua else 'Edge' 
    hc = random.choice(_HC)
    dm = random.choice(_DM)
    dpr = random.choice([1.0, 1.0, 1.0, 1.25])

    fp = Fingerprint(
        fingerprint_seed=random.getrandbits(32),
        fingerprint_platform={'win': 'windows', 'mac': 'macos', 'linux': 'linux'}.get(os_key, 'windows'),
        fingerprint_platform_version=ua_ver,
        fingerprint_brand=fp_brand,
        fingerprint_brand_version='',
        disable_spoofing=[],
        user_agent=ua,
        ua_platform=ua_plat,
        ua_platform_version=ua_ver,
        platform=js_plat,
        language=lang,
        languages=list(_LANGS[lang]),
        timezone=tz,
        locale=lang,
        hardware_concurrency=hc,
        device_memory=dm,
        screen=ScreenSpec(width=sw, height=sh, avail_height_offset=avail_off),
        window=WindowSpec(width=ww, height=wh),
        device_pixel_ratio=dpr,
        webgl=WebGLSpec(vendor=vendor, renderer=renderer),
        webgl_seed=random.getrandbits(32),
        canvas_mode=random.choices(["export", "full"], weights=[80, 20])[0],
        canvas_seed=random.getrandbits(32),
        canvas_strength=1,
        audio_mode="on",
        audio_seed=random.getrandbits(32),
        spoof_webdriver=True,
        webrtc_policy="disable_non_proxied_udp",
    )
    return fp
