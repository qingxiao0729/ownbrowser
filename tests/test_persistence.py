"""实测：cookie 跨重启持久化 + 指纹跨重启稳定 + 网络可达性。"""

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob.paths import TempDir

from ob.models import Profile
from ob.randomize import random_fingerprint
from ob.session import SessionManager
from ob.store import ProfileStore


def main() -> int:
    td = str(TempDir().__enter__())
    st = ProfileStore(td)
    sm = SessionManager(st)
    fp = random_fingerprint(seed=7)
    fp.canvas_mode = "full"
    fp.kernel = "cdp"
    p = st.save(Profile(name="persist", fingerprint=fp))

    # 1) 启动 → 设 cookie
    sm.launch(p.id, url="https://example.com")
    inst = sm._instances[p.id]
    inst.cdp.send("Network.enable")
    time.sleep(1.0)
    inst.cdp.evaluate("document.cookie='obtest=1; path=/; max-age=86400;'", await_promise=False)
    before = inst.cdp.evaluate("document.cookie", await_promise=False)
    print("cookie set         :", before)
    probe1 = sm.probe(p.id)
    sm.close(p.id)
    time.sleep(0.6)

    # 2) 重启同一 profile
    sm.launch(p.id, url="https://example.com")
    inst = sm._instances[p.id]
    time.sleep(1.2)
    after = inst.cdp.evaluate("document.cookie", await_promise=False)
    probe2 = sm.probe(p.id)
    print("cookie after restart:", after)
    print("UA same            :", probe1.get("userAgent") == probe2.get("userAgent"))
    print("TZ same            :", probe1.get("timezone") == probe2.get("timezone"))
    print("canvas same        :", probe1.get("canvasHash") == probe2.get("canvasHash"))
    print("webgl same         :", (probe1.get("webgl") or {}).get("renderer") == (probe2.get("webgl") or {}).get("renderer"))
    sm.close_all()
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
