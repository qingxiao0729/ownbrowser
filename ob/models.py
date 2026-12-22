"""数据模型：指纹画像 / Profile。全部可 JSON 序列化，便于落盘与走 HTTP API。"""

from __future__ import annotations

import copy
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from typing import Any


def _ms() -> int:
    return int(time.time() * 1000)


@dataclass
class ScreenSpec:
    width: int = 1920
    height: int = 1080
    # 任务栏占用的可视高度差额；availHeight = height - avail_height_offset
    avail_height_offset: int = 40
    color_depth: int = 24


@dataclass
class WindowSpec:
    width: int = 1360
    height: int = 860


@dataclass
class WebGLSpec:
    vendor: str = "Google Inc. (NVIDIA)"
    renderer: str = (
        "ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)"
    )


@dataclass
class ProxySpec:
    # 空字符串 = 不走代理。
    server: str = ""  # 例：http://host:port | socks5://host:port
    username: str = ""
    password: str = ""


@dataclass
class LocationSpec:
    """地理定位指纹（对应内核 --fingerprint-location=lat,lng,accuracy）。"""

    enabled: bool = False
    latitude: float = 0.0
    longitude: float = 0.0
    accuracy_meters: float = 25000.0


@dataclass
class Fingerprint:
    # ---- 内核（fingerprint-chromium）----
    # kernel: "auto" = 有 fc 内核就用（原生指纹），否则回退 CDP 注入；"cdp" = 强制注入模式
    kernel: str = "auto"
    fingerprint_seed: int = 0  # 0 = 用 canvas_seed 派生；1..2^32-1 = 直接作 --fingerprint
    fingerprint_platform: str = ""  # windows | macos | linux；空 = 由 ua_platform 推
    fingerprint_platform_version: str = ""  # 空 = 用 ua_platform_version
    fingerprint_brand: str = ""  # Chrome | Edge | Opera | Vivaldi；空 = Chrome
    fingerprint_brand_version: str = ""  # 空 = 跟随内核版本
    disable_spoofing: list[str] = field(default_factory=list)  # font | audio | canvas | clientrects | gpu

    # ---- 导航与身份 ----
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
    )
    ua_platform: str = "Windows"  # UA-CH platform: Windows / macOS / Linux
    ua_platform_version: str = "10.0.0"
    platform: str = "Win32"  # navigator.platform
    language: str = "zh-CN"
    languages: list[str] = field(default_factory=lambda: ["zh-CN", "zh", "en-US", "en"])
    timezone: str = "Asia/Shanghai"
    locale: str = "zh-CN"

    # ---- 硬件 / 屏幕 ----
    hardware_profile_id: str = ""  # 硬件画像模板 ID（可空）
    font_audit_enabled: bool = False  # 探测时是否附带字体一致性校验
    hardware_concurrency: int = 8
    device_memory: int = 8  # 0.5 | 1 | 2 | 4 | 8
    screen: ScreenSpec = field(default_factory=ScreenSpec)
    window: WindowSpec = field(default_factory=WindowSpec)
    device_pixel_ratio: float = 1.0
    spoof_screen: bool = True
    spoof_hardware: bool = True

    # ---- 图形 / 音频 / 画布 ----
    webgl: WebGLSpec = field(default_factory=WebGLSpec)
    webgl_seed: int = 0x5A17C0DE
    canvas_mode: str = "export"  # off | export | full
    canvas_seed: int = 0xC0FFEE01
    canvas_strength: int = 1
    audio_mode: str = "on"  # on | off
    audio_seed: int = 0xA0D10F00

    # ---- 自动化与网络痕迹 ----
    spoof_webdriver: bool = True
    webrtc_policy: str = "disable_non_proxied_udp"
    proxy: ProxySpec = field(default_factory=ProxySpec)
    # manual = 语言/时区/定位用上面手填的值；proxy = 启动时按代理出口国家推导
    network_identity_mode: str = "manual"
    location: LocationSpec = field(default_factory=LocationSpec)

    # ---- 启动 ----
    headless: str = "auto"  # auto | new | off
    start_url: str = ""
    extra_args: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Fingerprint":
        if not isinstance(data, dict):
            raise ValueError("fingerprint 必须是对象")
        base = asdict(cls())
        merged = _deep_merge(base, data)
        fp = cls()
        for f in fields(cls):
            setattr(fp, f.name, _coerce_field(f.name, merged.get(f.name, getattr(fp, f.name))))
        return fp

    def clone(self) -> "Fingerprint":
        return Fingerprint.from_dict(copy.deepcopy(self.to_dict()))


def _deep_merge(base: Any, patch: Any) -> Any:
    if isinstance(base, dict) and isinstance(patch, dict):
        out = dict(base)
        for k, v in patch.items():
            out[k] = _deep_merge(base.get(k), v) if k in base else v
        return out
    return copy.deepcopy(patch)


def _coerce_field(name: str, value: Any) -> Any:
    if name == "screen":
        return _dataclass_from_dict(ScreenSpec, value)
    if name == "window":
        return _dataclass_from_dict(WindowSpec, value)
    if name == "webgl":
        return _dataclass_from_dict(WebGLSpec, value)
    if name == "proxy":
        return _dataclass_from_dict(ProxySpec, value)
    if name == "location":
        return _location_from_dict(value)
    if name == "device_pixel_ratio":
        return float(value)
    if name == "languages":
        if isinstance(value, str):
            return [x.strip() for x in value.split(",") if x.strip()]
        return [str(x) for x in value]
    if name in {
        "hardware_concurrency",
        "device_memory",
        "webgl_seed",
        "canvas_seed",
        "canvas_strength",
        "audio_seed",
        "fingerprint_seed",
    }:
        return int(value)
    if name == "disable_spoofing":
        if isinstance(value, str):
            return [x.strip() for x in value.split(",") if x.strip()]
        return [str(x) for x in (value or [])]
    if name == "extra_args":
        return [str(x) for x in value]
    if name == "headless":
        if isinstance(value, bool):
            return "new" if value else "off"
        s = str(value or "").strip().lower()
        if s in ("new", "true", "1", "headless"):
            return "new"
        if s in ("off", "false", "0", "headed"):
            return "off"
        return "auto"
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value
    return value


def _location_from_dict(value: Any) -> LocationSpec:
    if isinstance(value, LocationSpec):
        return copy.deepcopy(value)
    if not isinstance(value, dict):
        return LocationSpec()
    return LocationSpec(
        enabled=bool(value.get("enabled", False)),
        latitude=float(value.get("latitude", 0.0) or 0.0),
        longitude=float(value.get("longitude", 0.0) or 0.0),
        accuracy_meters=float(value.get("accuracy_meters", 25000.0) or 25000.0),
    )


def _dataclass_from_dict(dc: type, value: Any) -> Any:
    if isinstance(value, dc):
        return copy.deepcopy(value)
    if value is None:
        return dc()
    if not isinstance(value, dict):
        raise ValueError(f"{dc.__name__} 必须是对象")
    obj = dc()
    for f in fields(dc):
        if f.name in value:
            setattr(obj, f.name, value[f.name])
    return obj


@dataclass
class Profile:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    name: str = "profile"
    notes: str = ""
    tags: list[str] = field(default_factory=list)
    extension_ids: list[str] = field(default_factory=list)
    created_at: int = field(default_factory=_ms)
    updated_at: int = field(default_factory=_ms)
    last_launched_at: int | None = None
    fingerprint: Fingerprint = field(default_factory=Fingerprint)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Profile":
        p = cls(
            id=str(data.get("id") or uuid.uuid4().hex[:12]),
            name=str(data.get("name") or "profile"),
            notes=str(data.get("notes") or ""),
            tags=[str(t) for t in (data.get("tags") or [])],
            extension_ids=[str(t) for t in (data.get("extension_ids") or [])],
            created_at=int(data.get("created_at") or _ms()),
            updated_at=int(data.get("updated_at") or _ms()),
            last_launched_at=(
                int(data["last_launched_at"]) if data.get("last_launched_at") else None
            ),
            fingerprint=Fingerprint.from_dict(data.get("fingerprint") or {}),
        )
        return p
