"""备份 / 导入（对应 Prism 的 profiles:export-backup / import-backup）。

备份为 zip，内容：
  manifest.json           {schemaVersion, createdAt, profiles: [{id, name}]}
  profiles/<id>/profile.json
  profiles/<id>/fingerprint.json
  profiles/<id>/extensions.json?（如果有）
不包含 chrome-profile（浏览器数据，体积大且本机绑定）。
"""

from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path
from typing import Any

from .models import Profile
from .store import ProfileStore

SCHEMA_VERSION = 1


def backups_dir(store: ProfileStore) -> Path:
    return store.vault / "backups"


def _safe_backup_path(store: ProfileStore, name: str) -> Path:
    """只允许 backups 目录下的 *.zip 文件名，防止路径穿越。"""
    name = str(name or "")
    if not name.endswith(".zip") or any(c in name for c in "/\\") or name.startswith(".") or ".." in name:
        raise ValueError(f"非法备份文件名: {name!r}")
    return backups_dir(store) / name


def list_backups(store: ProfileStore) -> list[dict[str, Any]]:
    """列出 backups 目录下的备份（按时间倒序），尽量读 manifest 里的 profile 数。"""
    d = backups_dir(store)
    out: list[dict[str, Any]] = []
    if not d.is_dir():
        return out
    for f in d.glob("*.zip"):
        try:
            stat = f.stat()
        except OSError:
            continue
        item: dict[str, Any] = {
            "name": f.name,
            "path": str(f),
            "sizeBytes": stat.st_size,
            "createdAt": int(stat.st_mtime * 1000),
            "profiles": [],
            "valid": False,
        }
        try:
            with zipfile.ZipFile(f) as zf:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            item["createdAt"] = int(manifest.get("createdAt") or item["createdAt"])
            item["profiles"] = [
                {"id": str(p.get("id") or ""), "name": str(p.get("name") or "")}
                for p in (manifest.get("profiles") or []) if isinstance(p, dict)
            ]
            item["valid"] = manifest.get("schemaVersion") == SCHEMA_VERSION
        except Exception:
            pass
        out.append(item)
    out.sort(key=lambda x: -x["createdAt"])
    return out


def delete_backup(store: ProfileStore, name: str) -> bool:
    p = _safe_backup_path(store, name)
    if not p.is_file():
        return False
    p.unlink()
    return True


def export_backup(store: ProfileStore, out_path: Path | None = None,
                  profile_ids: list[str] | None = None) -> Path:
    store.vault.mkdir(parents=True, exist_ok=True)
    backups = store.vault / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    if out_path is None:
        out_path = backups / f"backup-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    profiles = store.list()
    if profile_ids is not None:
        wanted = set(profile_ids)
        profiles = [p for p in profiles if p.id in wanted]

    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "createdAt": int(time.time() * 1000),
        "profiles": [{"id": p.id, "name": p.name} for p in profiles],
    }
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for p in profiles:
            d = store.profile_dir(p.id)
            for name in ("profile.json", "fingerprint.json"):
                src = d / name
                if src.is_file():
                    zf.write(src, f"profiles/{p.id}/{name}")
    return out_path


def import_backup(store: ProfileStore, path: Path) -> list[str]:
    """导入备份；每个 profile 生成新 id（不覆盖现有）。返回新 id 列表。"""
    path = Path(path)
    created: list[str] = []
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        if "manifest.json" not in names:
            raise ValueError("备份文件缺少 manifest.json")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        if manifest.get("schemaVersion") != SCHEMA_VERSION:
            raise ValueError("备份文件版本不支持")
        for entry in manifest.get("profiles") or []:
            pid = entry.get("id")
            if not pid:
                continue
            prof_path = f"profiles/{pid}/profile.json"
            if prof_path not in names:
                continue
            data = json.loads(zf.read(prof_path).decode("utf-8"))
            prof = Profile.from_dict(data)
            prof.id = ""
            prof = Profile.from_dict(prof.to_dict())  # 重新生成 id
            prof.created_at = int(time.time() * 1000)
            prof.updated_at = prof.created_at
            prof.last_launched_at = None
            store.save(prof)
            created.append(prof.id)
    return created
