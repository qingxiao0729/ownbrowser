"""硬件画像模板库 + 字体一致性校验（对齐 Prism 的 hardwareProfileId / gpuBucket / 字体审计）。"""

from __future__ import annotations

import copy
from typing import Any

from .models import Fingerprint, ScreenSpec, WebGLSpec, WindowSpec

HARDWARE_PROFILES: list[dict[str, Any]] = [
    {
        "id": "win10-rtx3060-1080p",
        "label": "Windows 10 · RTX 3060 · 1920x1080",
        "os": "windows",
        "gpu_bucket": "nvidia-ampere",
        "ua_platform": "Windows",
        "ua_platform_version": "10.0.0",
        "platform": "Win32",
        "fingerprint_platform": "windows",
        "hardware_concurrency": 12,
        "device_memory": 16,
        "screen": {"width": 1920, "height": 1080, "avail_height_offset": 40, "color_depth": 24},
        "window": {"width": 1360, "height": 860},
        "device_pixel_ratio": 1.0,
        "webgl": {
            "vendor": "Google Inc. (NVIDIA)",
            "renderer": "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)",
        },
    },
    {
        "id": "win11-rtx4060-1440p",
        "label": "Windows 11 · RTX 4060 · 2560x1440",
        "os": "windows",
        "gpu_bucket": "nvidia-ada",
        "ua_platform": "Windows",
        "ua_platform_version": "15.0.0",
        "platform": "Win32",
        "fingerprint_platform": "windows",
        "hardware_concurrency": 16,
        "device_memory": 16,
        "screen": {"width": 2560, "height": 1440, "avail_height_offset": 48, "color_depth": 24},
        "window": {"width": 1600, "height": 900},
        "device_pixel_ratio": 1.25,
        "webgl": {
            "vendor": "Google Inc. (NVIDIA)",
            "renderer": "ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Direct3D11 vs_5_0 ps_5_0, D3D11)",
        },
    },
    {
        "id": "win11-iris-xe-1080p",
        "label": "Windows 11 · Intel Iris Xe · 1920x1080",
        "os": "windows",
        "gpu_bucket": "intel-xe",
        "ua_platform": "Windows",
        "ua_platform_version": "15.0.0",
        "platform": "Win32",
        "fingerprint_platform": "windows",
        "hardware_concurrency": 8,
        "device_memory": 8,
        "screen": {"width": 1920, "height": 1080, "avail_height_offset": 48, "color_depth": 24},
        "window": {"width": 1280, "height": 800},
        "device_pixel_ratio": 1.25,
        "webgl": {
            "vendor": "Google Inc. (Intel)",
            "renderer": "ANGLE (Intel, Intel(R) Iris(R) Xe Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)",
        },
    },
    {
        "id": "win10-rx6600-1080p",
        "label": "Windows 10 · AMD RX 6600 · 1920x1080",
        "os": "windows",
        "gpu_bucket": "amd-rdna2",
        "ua_platform": "Windows",
        "ua_platform_version": "10.0.0",
        "platform": "Win32",
        "fingerprint_platform": "windows",
        "hardware_concurrency": 12,
        "device_memory": 16,
        "screen": {"width": 1920, "height": 1080, "avail_height_offset": 40, "color_depth": 24},
        "window": {"width": 1366, "height": 820},
        "device_pixel_ratio": 1.0,
        "webgl": {
            "vendor": "Google Inc. (AMD)",
            "renderer": "ANGLE (AMD, AMD Radeon RX 6600 Direct3D11 vs_5_0 ps_5_0, D3D11)",
        },
    },
    {
        "id": "macos-m2-1440",
        "label": "macOS 14 · Apple M2 · 1440x900@2x",
        "os": "macos",
        "gpu_bucket": "apple-m2",
        "ua_platform": "macOS",
        "ua_platform_version": "14.5.0",
        "platform": "MacIntel",
        "fingerprint_platform": "macos",
        "hardware_concurrency": 8,
        "device_memory": 8,
        "screen": {"width": 1440, "height": 900, "avail_height_offset": 25, "color_depth": 30},
        "window": {"width": 1280, "height": 800},
        "device_pixel_ratio": 2.0,
        "webgl": {
            "vendor": "Google Inc. (Apple)",
            "renderer": "ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)",
        },
    },
    {
        "id": "macos-m3-1512",
        "label": "macOS 15 · Apple M3 · 1512x982@2x",
        "os": "macos",
        "gpu_bucket": "apple-m3",
        "ua_platform": "macOS",
        "ua_platform_version": "15.1.0",
        "platform": "MacIntel",
        "fingerprint_platform": "macos",
        "hardware_concurrency": 10,
        "device_memory": 16,
        "screen": {"width": 1512, "height": 982, "avail_height_offset": 28, "color_depth": 30},
        "window": {"width": 1340, "height": 840},
        "device_pixel_ratio": 2.0,
        "webgl": {
            "vendor": "Google Inc. (Apple)",
            "renderer": "ANGLE (Apple, ANGLE Metal Renderer: Apple M3, Unspecified Version)",
        },
    },
    {
        "id": "macos-intel-iris-plus",
        "label": "macOS 13 · Intel Iris Plus · 1440x900@2x",
        "os": "macos",
        "gpu_bucket": "intel-mac",
        "ua_platform": "macOS",
        "ua_platform_version": "13.6.0",
        "platform": "MacIntel",
        "fingerprint_platform": "macos",
        "hardware_concurrency": 8,
        "device_memory": 16,
        "screen": {"width": 1440, "height": 900, "avail_height_offset": 25, "color_depth": 24},
        "window": {"width": 1280, "height": 780},
        "device_pixel_ratio": 2.0,
        "webgl": {
            "vendor": "Google Inc. (Intel Inc.)",
            "renderer": "ANGLE (Intel Inc., Intel(R) Iris(TM) Plus Graphics OpenGL Engine, OpenGL 4.1)",
        },
    },
    {
        "id": "linux-intel-mesa-1080p",
        "label": "Linux · Mesa Intel UHD · 1920x1080",
        "os": "linux",
        "gpu_bucket": "mesa-intel",
        "ua_platform": "Linux",
        "ua_platform_version": "6.5.0",
        "platform": "Linux x86_64",
        "fingerprint_platform": "linux",
        "hardware_concurrency": 8,
        "device_memory": 8,
        "screen": {"width": 1920, "height": 1080, "avail_height_offset": 32, "color_depth": 24},
        "window": {"width": 1360, "height": 840},
        "device_pixel_ratio": 1.0,
        "webgl": {
            "vendor": "Google Inc. (Intel)",
            "renderer": "ANGLE (Intel, Mesa Intel(R) UHD Graphics 630 (CFL GT2), OpenGL 4.6)",
        },
    },
]

_PROFILE_MAP = {p["id"]: p for p in HARDWARE_PROFILES}

# 典型平台特征字体，用于检测声称 OS 与本机字体库是否穿帮
OS_FONTS: dict[str, list[str]] = {
    "windows": [
        "Segoe UI", "Calibri", "Cambria", "Consolas", "Microsoft YaHei",
        "SimSun", "SimHei", "Malgun Gothic", "Meiryo", "Candara", "Constantia", "Corbel",
    ],
    "macos": [
        "Helvetica Neue", "San Francisco", "Menlo", "Monaco", "PingFang SC",
        "Hiragino Sans GB", "Apple Color Emoji", "Avenir", "Baskerville", "Gill Sans",
    ],
    "linux": [
        "DejaVu Sans", "Liberation Sans", "Ubuntu", "Noto Sans",
        "FreeSans", "Droid Sans", "Cantarell",
    ],
}

ALL_PROBE_FONTS: list[str] = list(dict.fromkeys(f for fl in OS_FONTS.values() for f in fl))


def list_profiles() -> list[dict[str, Any]]:
    return [copy.deepcopy(p) for p in HARDWARE_PROFILES]


def get_profile(pid: str) -> dict[str, Any] | None:
    p = _PROFILE_MAP.get(str(pid or ""))
    return copy.deepcopy(p) if p else None


def pick_by_seed(seed: int, os_name: str | None = None) -> dict[str, Any]:
    pool = HARDWARE_PROFILES
    if os_name:
        key = os_name.strip().lower()
        if "mac" in key:
            key = "macos"
        elif "lin" in key:
            key = "linux"
        else:
            key = "windows"
        filtered = [p for p in HARDWARE_PROFILES if p["os"] == key]
        if filtered:
            pool = filtered
    return copy.deepcopy(pool[abs(int(seed)) % len(pool)])


def apply_to_fingerprint(fp: Fingerprint, profile_id: str) -> dict[str, Any]:
    tpl = _PROFILE_MAP.get(str(profile_id or ""))
    if not tpl:
        raise KeyError(f"硬件画像模板不存在: {profile_id}")
    fp.hardware_profile_id = tpl["id"]
    fp.ua_platform = tpl["ua_platform"]
    fp.ua_platform_version = tpl["ua_platform_version"]
    fp.platform = tpl["platform"]
    fp.fingerprint_platform = tpl["fingerprint_platform"]
    fp.fingerprint_platform_version = tpl["ua_platform_version"]
    fp.hardware_concurrency = int(tpl["hardware_concurrency"])
    fp.device_memory = int(tpl["device_memory"])
    fp.screen = ScreenSpec(**tpl["screen"])
    fp.window = WindowSpec(**tpl["window"])
    fp.device_pixel_ratio = float(tpl["device_pixel_ratio"])
    fp.webgl = WebGLSpec(**tpl["webgl"])
    return copy.deepcopy(tpl)


def _normalize_os(claimed_os: str) -> str:
    s = str(claimed_os or "").strip().lower()
    if "mac" in s:
        return "macos"
    if "lin" in s:
        return "linux"
    return "windows"


def audit_fonts(detected: list[str], claimed_os: str) -> dict[str, Any]:
    """比对检出字体列表与声称 OS 的特征字体，输出一致性报告。"""
    os_key = _normalize_os(claimed_os)
    det_set = {str(f).strip() for f in (detected or []) if str(f).strip()}
    expected = OS_FONTS[os_key]
    matched = [f for f in expected if f in det_set]

    foreign: list[dict[str, str]] = []
    for other_os, fonts in OS_FONTS.items():
        if other_os == os_key:
            continue
        for f in fonts:
            if f in det_set and f not in expected:
                foreign.append({"font": f, "typicalOs": other_os})

    warnings: list[str] = []
    if not matched:
        warnings.append(f"未检出任何 {os_key} 特征字体，可能存在跨平台穿帮。")
    if foreign:
        sample = ", ".join(x["font"] for x in foreign[:5])
        warnings.append(f"检出 {len(foreign)} 个其他平台特征字体：{sample}")

    expected_ratio = (len(matched) / len(expected)) if expected else 1.0
    penalty = min(60, len(foreign) * 12)
    score = max(0, min(100, int(round(expected_ratio * 100)) - penalty))
    if matched and not foreign:
        score = max(score, 75)

    return {
        "claimedOs": os_key,
        "detectedCount": len(det_set),
        "detectedFonts": sorted(det_set),
        "matchedExpected": matched,
        "foreignFonts": foreign,
        "score": score,
        "consistent": bool(matched) and not foreign,
        "warnings": warnings,
    }
