"""自检：产品功能相关 HTTP 端点（代理库 / 回收站 / 备份 / 存储 / 扩展）。"""

from __future__ import annotations

import json
import sys
import threading
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob.paths import TempDir
from ob.server import create_server
from ob.session import SessionManager
from ob.store import ProfileStore

OK = True


def check(cond, label, detail=""):
    global OK
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
    OK = OK and bool(cond)


def _req(url, method="GET", payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


def main() -> int:
    with TempDir() as td:
        st = ProfileStore(Path(td) / "profiles")
        sm = SessionManager(st)
        srv = create_server(st, sm, host="127.0.0.1", port=0)
        host, port = srv.server_address[:2]
        base = f"http://{host}:{port}"
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            # ---- 代理库 ----
            code, body = _req(f"{base}/api/proxies", "POST", {"name": "p1", "host": "1.2.3.4", "port": 8080})
            check(code == 201 and body["proxy"]["name"] == "p1", "HTTP：代理新增")
            pid = body["proxy"]["id"]
            code, body = _req(f"{base}/api/proxies")
            check(code == 200 and len(body["proxies"]) == 1, "HTTP：代理列表")
            code, body = _req(f"{base}/api/proxies/{pid}", "PUT", {"name": "p1b"})
            check(code == 200 and body["proxy"]["name"] == "p1b", "HTTP：代理更新")
            code, body = _req(f"{base}/api/proxies/import", "POST", {"text": "2.2.2.2:2222\n3.3.3.3:3333"})
            check(code == 200 and body["count"] == 2, "HTTP：代理导入")
            code, body = _req(f"{base}/api/proxies/{pid}", "DELETE")
            check(code == 200 and body["ok"], "HTTP：代理删除")

            # ---- 回收站 ----
            profs = _req(f"{base}/api/profiles")[1]["profiles"]
            target = profs[0]["id"]
            code, body = _req(f"{base}/api/profiles/{target}/trash", "POST", {})
            check(code == 200 and body["ok"], "HTTP：移入回收站")
            code, body = _req(f"{base}/api/trash")
            check(code == 200 and any(x["id"] == target for x in body["items"]), "HTTP：回收站列表")
            code, body = _req(f"{base}/api/trash/{target}/restore", "POST", {})
            check(code == 200 and body["ok"], "HTTP：从回收站还原")

            # ---- 备份 ----
            code, body = _req(f"{base}/api/backups", "POST", {"profileIds": [target]})
            check(code == 200 and body["path"], "HTTP：导出备份", body.get("path", ""))
            path = body["path"]
            code, body = _req(f"{base}/api/backups/import", "POST", {"path": path})
            check(code == 200 and len(body["created"]) == 1, "HTTP：导入备份")
            code, body = _req(f"{base}/api/backups")
            names = [b["name"] for b in body.get("backups", [])]
            check(code == 200 and Path(path).name in names, "HTTP：备份列表", str(names))
            item = next((b for b in body.get("backups", []) if b["name"] == Path(path).name), {})
            check(item.get("valid") and len(item.get("profiles") or []) == 1 and item.get("sizeBytes", 0) > 0,
                  "HTTP：备份列表带 manifest 信息")
            code, body = _req(f"{base}/api/backups/..%5Cevil.zip", "DELETE")
            check(code == 400, "HTTP：删除备份拒绝路径穿越", str(code))
            code, body = _req(f"{base}/api/backups/{Path(path).name}", "DELETE")
            check(code == 200 and body["ok"] and not Path(path).exists(), "HTTP：删除备份")
            code, body = _req(f"{base}/api/backups/{Path(path).name}", "DELETE")
            check(code == 404, "HTTP：重复删除备份 404")

            # ---- 存储 ----
            code, body = _req(f"{base}/api/storage")
            check(code == 200 and "totalBytes" in body, "HTTP：存储概览")
            code, body = _req(f"{base}/api/storage/clear-cache", "POST", {"profileId": target})
            check(code == 200 and "removedBytes" in body, "HTTP：清理缓存")

            # ---- 扩展 ----
            ext_src = Path(td) / "ext"
            ext_src.mkdir()
            (ext_src / "manifest.json").write_text(json.dumps({"name": "E1", "version": "1.0", "manifest_version": 3}), encoding="utf-8")
            code, body = _req(f"{base}/api/extensions/import", "POST", {"path": str(ext_src)})
            check(code == 201 and body["extension"]["name"] == "E1", "HTTP：扩展导入")
            eid = body["extension"]["id"]
            code, body = _req(f"{base}/api/extensions")
            check(code == 200 and len(body["extensions"]) == 1, "HTTP：扩展列表")
            code, body = _req(f"{base}/api/profiles/{target}/extensions", "POST", {"extensionIds": [eid]})
            check(code == 200 and body["profile"]["extension_ids"] == [eid], "HTTP：profile 绑定扩展")
            code, body = _req(f"{base}/api/extensions/{eid}", "DELETE")
            check(code == 200 and body["ok"], "HTTP：扩展删除")
            check(body.get("unbound") == 1, "HTTP：删除扩展时自动从 profile 解绑", str(body.get("unbound")))
            prof = _req(f"{base}/api/profiles/{target}")[1]["profile"]
            check(prof.get("extension_ids") == [], "HTTP：profile 的 extension_ids 已清空")
        finally:
            srv.shutdown()
            srv.server_close()
            try:
                srv.app_state.scheduler.shutdown()
            except Exception:
                pass
            sm.close_all()

    print("\n" + ("全部通过" if OK else "存在失败"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
