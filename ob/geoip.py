"""代理出口身份解析：让语言 / 时区 / 定位跟着代理出口国家走。

对应 Prism 的 effectiveNetworkIdentity：`network_identity_mode == "proxy"` 且配置了代理时，
启动前经代理查询出口 IP 的国家信息，推导出 language / accept-languages / timezone / 地理坐标。
查不到就退回手填值，不影响启动。
"""

from __future__ import annotations

from typing import Any

# 国家码 -> (language, accept-languages)。与 Prism 的表一致。
COUNTRY_LOCALES: dict[str, tuple[str, str]] = {
    "AU": ("en-AU", "en-AU,en"),
    "BR": ("pt-BR", "pt-BR,pt,en-US,en"),
    "CA": ("en-CA", "en-CA,en-US,en"),
    "CN": ("zh-CN", "zh-CN,zh,en-US,en"),
    "DE": ("de-DE", "de-DE,de,en-US,en"),
    "ES": ("es-ES", "es-ES,es,en-US,en"),
    "FR": ("fr-FR", "fr-FR,fr,en-US,en"),
    "GB": ("en-GB", "en-GB,en-US,en"),
    "HK": ("zh-HK", "zh-HK,zh-TW,zh,en-US,en"),
    "ID": ("id-ID", "id-ID,id,en-US,en"),
    "IN": ("en-IN", "en-IN,en"),
    "IT": ("it-IT", "it-IT,it,en-US,en"),
    "JP": ("ja-JP", "ja-JP,ja,en-US,en"),
    "KR": ("ko-KR", "ko-KR,ko,en-US,en"),
    "MX": ("es-MX", "es-MX,es,en-US,en"),
    "MY": ("ms-MY", "ms-MY,ms,en-US,en"),
    "NL": ("nl-NL", "nl-NL,nl,en-US,en"),
    "PH": ("en-PH", "en-PH,en-US,en"),
    "RU": ("ru-RU", "ru-RU,ru,en-US,en"),
    "SG": ("en-SG", "en-SG,en-US,en"),
    "TH": ("th-TH", "th-TH,th,en-US,en"),
    "TW": ("zh-TW", "zh-TW,zh,en-US,en"),
    "US": ("en-US", "en-US,en"),
    "VN": ("vi-VN", "vi-VN,vi,en-US,en"),
}

DEFAULT_GEO_URL = (
    "http://ip-api.com/json/?fields=status,country,countryCode,timezone,lat,lon,query"
)


def locale_for_country(country: str | None) -> tuple[str, str] | None:
    return COUNTRY_LOCALES.get((country or "").upper())


def parse_geo_response(data: dict[str, Any]) -> dict[str, Any] | None:
    """把 ip-api 风格的响应转成统一身份结构；不完整则返回 None。"""
    if not isinstance(data, dict):
        return None
    if data.get("status") not in (None, "success"):
        return None
    country = data.get("countryCode") or data.get("country_code")
    loc = locale_for_country(country)
    timezone = data.get("timezone")
    lat = data.get("lat", data.get("latitude"))
    lon = data.get("lon", data.get("longitude"))
    if not country or not loc or not timezone or lat is None or lon is None:
        return None
    language, accept = loc
    return {
        "ip": data.get("query") or data.get("ip"),
        "country": country.upper(),
        "timezone": timezone,
        "latitude": float(lat),
        "longitude": float(lon),
        "accuracyMeters": float(data.get("accuracy") or 25000),
        "language": language,
        "languages": [x for x in accept.split(",") if x],
    }


def resolve(proxy_server: str, username: str = "", password: str = "",
            url: str = DEFAULT_GEO_URL, timeout: float = 6.0) -> dict[str, Any] | None:
    """经代理查询出口地理身份。失败返回 None（调用方退回手填值）。"""
    if not proxy_server:
        return None
    proxies = {"http": proxy_server, "https": proxy_server}
    try:
        import requests

        auth = None
        if username or password:
            from requests.auth import HTTPProxyAuth

            auth = HTTPProxyAuth(username, password)
        resp = requests.get(url, proxies=proxies, auth=auth, timeout=timeout)
        resp.raise_for_status()
        return parse_geo_response(resp.json())
    except Exception:
        return None


def apply_to_fingerprint(fp: Any, identity: dict[str, Any] | None) -> bool:
    """把出口身份写进指纹画像；身份为空则不动。返回是否应用。"""
    if not identity:
        return False
    fp.language = identity.get("language") or fp.language
    langs = identity.get("languages")
    if langs:
        fp.languages = list(langs)
    fp.timezone = identity.get("timezone") or fp.timezone
    fp.locale = fp.language
    loc = getattr(fp, "location", None)
    if loc is not None and identity.get("latitude") is not None:
        loc.enabled = True
        loc.latitude = float(identity["latitude"])
        loc.longitude = float(identity["longitude"])
        loc.accuracy_meters = float(identity.get("accuracyMeters") or 25000)
    return True
