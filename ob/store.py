"""Profile 存储：每个 profile 一个目录（fingerprint.json + profile.json），原子写。"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from .models import Profile

STORE_LOCK = threading.RLock()


def project_root() -> Path:
    """应用根目录（兼容源码与 PyInstaller 冻结版）。"""
    from .paths import app_root
    return app_root()


def default_store_dir() -> Path:
    env = os.environ.get("OB_PROFILES_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return (project_root() / "data" / "profiles").resolve()


class ProfileStore:
    def __init__(self, root: Path | str | None = None):
        self.root = Path(root).expanduser().resolve() if root else default_store_dir()
        self.root.mkdir(parents=True, exist_ok=True)
        # vault = 应用数据根目录（profiles 的上一级）：scheduler / automation / mcp / logs 都落在这里
        self.vault = self.root.parent

    # ---------- 路径 ----------
    def profile_dir(self, pid: str) -> Path:
        if not pid or any(c in pid for c in "/\\.."):
            raise ValueError(f"非法 profile id: {pid!r}")
        return self.root / pid

    def chrome_profile_dir(self, pid: str) -> Path:
        return self.profile_dir(pid) / "chrome-profile"

    # ---------- 读写 ----------
    def _profile_path(self, pid: str) -> Path:
        return self.profile_dir(pid) / "profile.json"

    @staticmethod
    def _write_json(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".tmp{os.getpid()}")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    def exists(self, pid: str) -> bool:
        return self._profile_path(pid).is_file()

    def get(self, pid: str) -> Profile | None:
        with STORE_LOCK:
            p = self._profile_path(pid)
            if not p.is_file():
                return None
            with open(p, "r", encoding="utf-8") as f:
                return Profile.from_dict(json.load(f))

    def list(self) -> list[Profile]:
        with STORE_LOCK:
            out: list[Profile] = []
            for d in sorted(self.root.iterdir(), key=lambda x: x.name):
                if not d.is_dir():
                    continue
                p = d / "profile.json"
                if not p.is_file():
                    continue
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        out.append(Profile.from_dict(json.load(f)))
                except Exception:
                    continue
            out.sort(key=lambda x: -(x.last_launched_at or x.updated_at))
            return out

    def save(self, prof: Profile) -> Profile:
        with STORE_LOCK:
            prof.updated_at = int(time.time() * 1000)
            d = self.profile_dir(prof.id)
            d.mkdir(parents=True, exist_ok=True)
            self._write_json(d / "profile.json", prof.to_dict())
            self._write_json(d / "fingerprint.json", prof.fingerprint.to_dict())
            return prof

    def delete(self, pid: str, purge_data: bool = True) -> bool:
        with STORE_LOCK:
            d = self.profile_dir(pid)
            if not d.is_dir():
                return False
            if purge_data:
                shutil.rmtree(d, ignore_errors=True)
            else:
                for name in ("profile.json", "fingerprint.json"):
                    try:
                        (d / name).unlink()
                    except FileNotFoundError:
                        pass
            return True

    def duplicate(self, pid: str, new_name: str | None = None) -> Profile:
        with STORE_LOCK:
            src = self.get(pid)
            if not src:
                raise KeyError(pid)
            prof = Profile.from_dict(src.to_dict())
            prof.id = ""
            prof = Profile.from_dict(prof.to_dict())  # 重新生成 id
            prof.name = new_name or f"{src.name}-copy"
            prof.created_at = int(time.time() * 1000)
            prof.updated_at = prof.created_at
            prof.last_launched_at = None
            return self.save(prof)

    # ---------- 回收站 ----------
    @property
    def trash_dir(self) -> Path:
        return self.vault / "trash"

    def trash(self, pid: str) -> bool:
        """把 profile 目录移到回收站（不删数据）。"""
        with STORE_LOCK:
            d = self.profile_dir(pid)
            if not d.is_dir():
                return False
            self.trash_dir.mkdir(parents=True, exist_ok=True)
            target = self.trash_dir / pid
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
            shutil.move(str(d), str(target))
            meta = target / ".trashed.json"
            try:
                meta.write_text(
                    json.dumps({"trashedAt": int(time.time() * 1000)}, ensure_ascii=False),
                    encoding="utf-8",
                )
            except Exception:
                pass
            return True

    def list_trash(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.trash_dir.is_dir():
            return out
        for d in sorted(self.trash_dir.iterdir(), key=lambda x: x.name):
            if not d.is_dir():
                continue
            name = d.name
            try:
                pj = json.loads((d / "profile.json").read_text(encoding="utf-8"))
                name = str(pj.get("name") or d.name)
            except Exception:
                pass
            trashed_at = None
            try:
                meta = json.loads((d / ".trashed.json").read_text(encoding="utf-8"))
                trashed_at = meta.get("trashedAt")
            except Exception:
                try:
                    trashed_at = int(d.stat().st_mtime * 1000)
                except Exception:
                    pass
            out.append({"id": d.name, "name": name, "trashedAt": trashed_at})
        return out

    def restore(self, pid: str, new_name: str | None = None) -> Profile | None:
        with STORE_LOCK:
            src = self.trash_dir / pid
            if not src.is_dir():
                return None
            dest = self.root / pid
            if dest.exists():
                raise ValueError("同名 profile 已存在，无法还原")
            shutil.move(str(src), str(dest))
            try:
                (dest / ".trashed.json").unlink()
            except FileNotFoundError:
                pass
            prof = self.get(pid)
            if prof and new_name:
                prof.name = new_name
                self.save(prof)
            return prof

    def purge(self, pid: str) -> bool:
        with STORE_LOCK:
            d = self.trash_dir / pid
            if not d.is_dir():
                return False
            shutil.rmtree(d, ignore_errors=True)
            return True

    def purge_older_than(self, retention_days: int) -> int:
        """清理回收站里超过保留期的条目，返回清理数量。"""
        if not isinstance(retention_days, int) or retention_days <= 0:
            return 0
        cutoff = time.time() * 1000 - retention_days * 24 * 3600 * 1000
        n = 0
        for item in self.list_trash():
            if item.get("trashedAt") and item["trashedAt"] < cutoff:
                if self.purge(item["id"]):
                    n += 1
        return n
