"""Cookie 导出 / 导入（对应 Prism 的 profiles:export-cookies / import-cookies）。

走 CDP 的 Network.getAllCookies / Network.setCookies，只能对运行中的 profile 操作。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


def _inst(sessions, pid: str):
    inst = sessions._instances.get(pid)
    if not inst or not inst.cdp or not sessions.is_running(pid):
        raise RuntimeError("profile 未运行，无法操作 cookie")
    return inst


def export_cookies(sessions, pid: str) -> list[dict[str, Any]]:
    inst = _inst(sessions, pid)
    inst.cdp.send("Network.enable")
    r = inst.cdp.send("Network.getAllCookies")
    return r.get("cookies", [])


def export_to_file(sessions, pid: str, out_path: Path | None = None) -> Path:
    cookies = export_cookies(sessions, pid)
    if out_path is None:
        exports = sessions.store.vault / "exports"
        exports.mkdir(parents=True, exist_ok=True)
        out_path = exports / f"cookies-{pid}.json"
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schemaVersion": 1, "exportedAt": int(time.time() * 1000),
               "profileId": pid, "cookies": cookies}
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_path


def import_cookies(sessions, pid: str, cookies: list[dict[str, Any]]) -> int:
    inst = _inst(sessions, pid)
    inst.cdp.send("Network.enable")
    # 只保留 CDP 认识的字段，避免 setCookies 报错
    allowed = {
        "name", "value", "url", "domain", "path", "secure", "httpOnly",
        "sameSite", "expires", "size", "session", "priority", "sameParty",
        "sourceScheme", "sourcePort", "partitionKey",
    }
    cleaned = []
    for c in cookies or []:
        if not isinstance(c, dict):
            continue
        item = {k: v for k, v in c.items() if k in allowed}
        if "name" not in item or "value" not in item:
            continue
        cleaned.append(item)
    if cleaned:
        inst.cdp.send("Network.setCookies", {"cookies": cleaned})
    return len(cleaned)


def import_from_file(sessions, pid: str, path: Path) -> int:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cookies = data.get("cookies") if isinstance(data, dict) else data
    return import_cookies(sessions, pid, cookies or [])
