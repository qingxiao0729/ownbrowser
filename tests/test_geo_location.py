"""自检：地理定位指纹 + 代理出口身份推导（无需真实网络）。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob import geoip
from ob.kernel import describe_kernel, find_kernel, native_switches
from ob.models import Fingerprint, LocationSpec

OK = True


def check(cond, label, detail=""):
    global OK
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
    OK = OK and bool(cond)


def main() -> int:
    # ---------- 定位字段 ----------
    fp = Fingerprint()
    check(fp.location.enabled is False, "模型：定位默认关闭")
    check(fp.network_identity_mode == "manual", "模型：网络身份默认 manual")

    fp2 = Fingerprint.from_dict({
        "location": {"enabled": True, "latitude": 31.2304, "longitude": 121.4737, "accuracy_meters": 1000},
        "network_identity_mode": "proxy",
    })
    check(fp2.location.enabled and abs(fp2.location.latitude - 31.2304) < 1e-6, "模型：定位字段解析", str(fp2.location))
    check(fp2.network_identity_mode == "proxy", "模型：网络身份 proxy")

    # ---------- 内核开关 ----------
    k = find_kernel(prefer="native")
    sw = native_switches(fp2, k, kernel_version=k.version)
    joined = " ".join(sw)
    check("--fingerprint-location=31.2304,121.4737,1000.0" in joined, "参数：--fingerprint-location", joined[-120:])

    fp_off = Fingerprint()
    sw_off = " ".join(native_switches(fp_off, k, kernel_version=k.version))
    check("--fingerprint-location" not in sw_off, "参数：定位关闭时不传")

    # ---------- geoip 解析 ----------
    sample = {
        "status": "success", "country": "Japan", "countryCode": "JP",
        "timezone": "Asia/Tokyo", "lat": 35.6895, "lon": 139.6917, "query": "1.2.3.4",
    }
    ident = geoip.parse_geo_response(sample)
    check(ident is not None, "geoip：解析成功")
    check(ident["language"] == "ja-JP" and ident["timezone"] == "Asia/Tokyo", "geoip：语言/时区", str(ident))
    check(ident["languages"] == ["ja-JP", "ja", "en-US", "en"], "geoip：accept-languages", str(ident["languages"]))
    check(abs(ident["latitude"] - 35.6895) < 1e-6, "geoip：纬度")

    # 不完整响应
    check(geoip.parse_geo_response({"status": "fail"}) is None, "geoip：失败响应返回 None")
    check(geoip.parse_geo_response({}) is None, "geoip：空响应返回 None")
    # 无代理
    check(geoip.resolve("") is None, "geoip：无代理时不查")

    # ---------- 身份写回指纹 ----------
    fp3 = Fingerprint()
    applied = geoip.apply_to_fingerprint(fp3, ident)
    check(applied is True, "应用：身份写回")
    check(fp3.language == "ja-JP" and fp3.timezone == "Asia/Tokyo", "应用：语言/时区更新")
    check(fp3.location.enabled is True and abs(fp3.location.latitude - 35.6895) < 1e-6, "应用：定位更新")
    check(fp3.locale == "ja-JP", "应用：locale 跟随 language")

    # 无身份时不动
    fp4 = Fingerprint(language="zh-CN", timezone="Asia/Shanghai")
    before = (fp4.language, fp4.timezone, fp4.location.enabled)
    geoip.apply_to_fingerprint(fp4, None)
    check((fp4.language, fp4.timezone, fp4.location.enabled) == before, "应用：空身份不改动")

    # ---------- 模型序列化往返 ----------
    d = fp2.to_dict()
    back = Fingerprint.from_dict(d)
    check(back.location.enabled and back.network_identity_mode == "proxy", "序列化：往返一致")

    print("\n" + ("全部通过" if OK else "存在失败"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
