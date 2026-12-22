"""内核管理：发现 / 选择 / 校验 fingerprint-chromium 内核，并生成内核级指纹参数。

内核级指纹参数（fingerprint-chromium，实测 144 / 150 可用）：
  --fingerprint=<seed>                   指纹种子（决定 canvas/webgl/audio 等随机化）
  --fingerprint-platform=windows|macos|linux
  --fingerprint-platform-version=<ver>   UA 里的平台版本
  --fingerprint-brand=Chrome|Edge|...
  --fingerprint-brand-version=<ver>
  --fingerprint-hardware-concurrency=N
  --fingerprint-screen-width / -height   （144/150 实测**不生效**，见 README 说明）
  --fingerprint-device-scale-factor      （同上，不生效；改用 --force-device-scale-factor）
  --disable-spoofing=font,audio,canvas,clientrects,gpu
  --lang / --accept-lang / --timezone
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

# 内核候选顺序：动态扫描 paths.kernels_root()（优先 fc150 > fc144 > 其他），其次系统 Chrome / Edge
_SYSTEM_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Chromium\Application\chrome.exe",
]
SWITCHES = [
    "--fingerprint=",
    "--fingerprint-platform=",
    "--fingerprint-brand=",
    "--fingerprint-hardware-concurrency=",
    "--disable-spoofing=",
    "--fingerprint-render-identity=",
]
_KNOWN_SWITCH_TOKENS = (
    b"fingerprint-platform",
    b"fingerprint-hardware-concurrency",
    b"disable-spoofing",
    b"fingerprint-brand",
    b"fingerprint-location",
    b"fingerprint-render-identity",
)
_REQUIRED_NATIVE_TOKENS = (
    "fingerprint-platform",
    "fingerprint-hardware-concurrency",
    "disable-spoofing",
)
_ALLOWED_DISABLE = {"font", "audio", "canvas", "clientrects", "gpu"}


class KernelInfo(dict):
    @property
    def path(self) -> str:
        return self["path"]

    @property
    def native(self) -> bool:
        return bool(self.get("native"))

    @property
    def version(self) -> str:
        return self.get("version", "")

    @property
    def engine(self) -> str:
        return self.get("engine", "")

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)


def _file_version(exe: str) -> str:
    """读 PE 里的 FileVersion（Windows）。"""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-Item '{exe}').VersionInfo.FileVersion"],
            capture_output=True, text=True, timeout=20,
        ).stdout.strip()
        if out:
            return out
    except Exception:
        pass
    return ""


def scan_native_switches(exe: str) -> list[str]:
    """用 mmap 扫描相邻 chrome.dll 支持的原生开关名（不带前导 '--'）。"""
    import mmap

    dll = Path(exe).with_name("chrome.dll")
    if not dll.is_file():
        return []
    found: list[str] = []
    try:
        size = dll.stat().st_size
        if size <= 0:
            return []
        with open(dll, "rb") as f:
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                for tok in _KNOWN_SWITCH_TOKENS:
                    if mm.find(tok) != -1:
                        found.append(tok.decode("ascii"))
    except Exception:
        return []
    return found


def path_has_native_switches(exe: str) -> bool:
    """相邻 chrome.dll 里是否带 fingerprint-chromium 的内核开关串。

    注意：DLL 里的开关名不带前导 '--'（由 //base 的 CommandLine 在解析时去掉）。
    """
    found = set(scan_native_switches(exe))
    return all(tok in found for tok in _REQUIRED_NATIVE_TOKENS)


def describe_kernel(exe: str) -> KernelInfo:
    native = path_has_native_switches(exe)
    info = KernelInfo(
        path=str(Path(exe)),
        native=native,
        version=_file_version(exe) or _guess_version_from_path(exe),
        engine="fingerprint-chromium" if native else "system-chromium",
    )
    return info


def _guess_version_from_path(exe: str) -> str:
    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", exe)
    return m.group(1) if m else ""


def find_kernel(prefer: str = "auto", explicit: str | None = None) -> KernelInfo:
    """选内核：
      explicit 给定 → 用它
      环境变量 OB_CHROME → 用它
      prefer="native" → 只找原生指纹内核（找不到报错）
      prefer="cdp" / "system" → 只用系统浏览器
      prefer="auto" → 先找原生指纹内核，再退系统浏览器
    """
    if explicit and Path(explicit).is_file():
        return describe_kernel(explicit)
    env = os.environ.get("OB_CHROME")
    if env and Path(env).is_file():
        return describe_kernel(env)

    def _kernel_sort_key(exe: Path) -> tuple[int, int, str]:
        s = str(exe).lower()
        name = exe.parent.name.lower()
        if "fc150" in s:
            return (0, 0, s)
        if "fc144" in s:
            return (0, 1, s)
        # 优先版本号更高的 fc* 目录，其次其它目录
        m = re.search(r"fc(\d+)", s)
        if m:
            return (1, -int(m.group(1)), s)
        if "fingerprint" in s or "fingerprint" in name:
            return (2, 0, s)
        return (3, 0, s)

    def first_native() -> KernelInfo | None:
        from .paths import kernels_root

        base = kernels_root()
        if not base.is_dir():
            return None
        exes = sorted(base.rglob("chrome.exe"), key=_kernel_sort_key)
        for exe in exes:
            if path_has_native_switches(str(exe)):
                return describe_kernel(str(exe))
        for exe in exes:
            if "fc" in str(exe).lower() or "fingerprint" in str(exe).lower():
                return describe_kernel(str(exe))
        return None

    def first_system() -> KernelInfo | None:
        for c in _SYSTEM_CANDIDATES:
            if Path(c).is_file():
                return describe_kernel(c)
        found = shutil.which("chrome") or shutil.which("chromium") or shutil.which("msedge")
        if found:
            return describe_kernel(found)
        return None

    if prefer in ("native", "fc", "fingerprint"):
        k = first_native()
        if not k:
            raise FileNotFoundError(
                "找不到 fingerprint-chromium 内核；放到 kernels/fc144 或 kernels/fc150，或设置 OB_CHROME"
            )
        return k
    if prefer in ("cdp", "system"):
        k = first_system()
        if not k:
            raise FileNotFoundError("找不到系统 Chromium 浏览器")
        return k
    k = first_native()
    if k:
        return k
    k = first_system()
    if k:
        return k
    raise FileNotFoundError("找不到任何浏览器内核")


def native_switches(fp: Any, kernel: KernelInfo, kernel_version: str | None = None) -> list[str]:
    """把 Fingerprint 翻译成内核级启动参数。"""
    if not kernel.native:
        return []
    platform = (fp.fingerprint_platform or "").lower()
    if not platform:
        ua_plat = (fp.ua_platform or "").lower()
        platform = "macos" if "mac" in ua_plat else "windows"
        if "linux" in ua_plat:
            platform = "linux"

    seed = fp.fingerprint_seed or (fp.canvas_seed or 0) & 0xFFFFFFFF
    brand = (fp.fingerprint_brand or "Chrome").strip()
    args: list[str] = [
        f"--fingerprint={seed}",
        f"--fingerprint-platform={platform}",
        f"--fingerprint-brand={brand}",
        f"--fingerprint-hardware-concurrency={max(1, int(fp.hardware_concurrency))}",
    ]
    ver = fp.fingerprint_brand_version or fp.ua_platform_version
    if fp.fingerprint_platform_version:
        args.append(f"--fingerprint-platform-version={fp.fingerprint_platform_version}")
    elif ver:
        args.append(f"--fingerprint-platform-version={ver}")
    if fp.fingerprint_brand_version:
        args.append(f"--fingerprint-brand-version={fp.fingerprint_brand_version}")
    elif kernel_version:
        args.append(f"--fingerprint-brand-version={kernel_version}")
    if fp.language:
        args.append(f"--lang={fp.language}")
    if fp.languages:
        args.append(f"--accept-lang={','.join(fp.languages)}")
    if fp.timezone:
        args.append(f"--timezone={fp.timezone}")
    # 只允许五个合法面
    disable = [x for x in (fp.disable_spoofing or []) if x in _ALLOWED_DISABLE]
    if disable:
        args.append(f"--disable-spoofing={','.join(disable)}")
    # 地理定位（fc144/fc150 原生支持 --fingerprint-location=lat,lng,accuracy）
    loc = getattr(fp, "location", None)
    if loc is not None and getattr(loc, "enabled", False):
        args.append(
            f"--fingerprint-location={loc.latitude},{loc.longitude},{loc.accuracy_meters}"
        )
    # WebRTC
    if fp.webrtc_policy == "disable_non_proxied_udp":
        args.append("--disable-non-proxied-udp")
    # 注意：--fingerprint-screen-width/height 与 --fingerprint-device-scale-factor
    # 在实测的 144/150 内核里不生效（被引擎忽略）。这里不再传，改由 CDP 处理。
    return args


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
