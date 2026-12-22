"""扩展管理（对应 Prism 的 extensions:*）。

扩展存放在 <vault>/extensions/<id>/（目录形式，需含 manifest.json）。
profile 通过 `extension_ids` 启用，启动时传给内核 `--load-extension=path1,path2`。
"""

from __future__ import annotations

import json
import shutil
import time
import uuid
from pathlib import Path
from typing import Any


class ExtensionStore:
    def __init__(self, vault: Path):
        self.vault = Path(vault)
        self.root = self.vault / "extensions"
        self.root.mkdir(parents=True, exist_ok=True)

    def _manifest(self, d: Path) -> dict[str, Any]:
        try:
            return json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        except Exception:
            return {}

    def list(self) -> list[dict[str, Any]]:
        out = []
        for d in sorted(self.root.iterdir(), key=lambda x: x.name):
            if not d.is_dir():
                continue
            info = self._manifest(d)
            out.append({
                "id": d.name,
                "name": str(info.get("name") or d.name),
                "version": str(info.get("version") or ""),
                "path": str(d),
                "enabled": True,
                "createdAt": int(d.stat().st_mtime * 1000),
            })
        return out

    def get(self, eid: str) -> dict[str, Any] | None:
        d = self.root / eid
        if not d.is_dir():
            return None
        info = self._manifest(d)
        return {
            "id": eid, "name": str(info.get("name") or eid),
            "version": str(info.get("version") or ""), "path": str(d),
        }

    def import_dir(self, src: Path) -> dict[str, Any]:
        """导入一个解压好的扩展目录（必须含 manifest.json）。"""
        src = Path(src).resolve()
        if not src.is_dir():
            raise ValueError("扩展目录不存在")
        if not (src / "manifest.json").is_file():
            raise ValueError("目录里没有 manifest.json")
        info = self._manifest(src)
        eid = uuid.uuid4().hex[:12]
        dest = self.root / eid
        shutil.copytree(src, dest, dirs_exist_ok=False)
        return {
            "id": eid,
            "name": str(info.get("name") or src.name),
            "version": str(info.get("version") or ""),
            "path": str(dest),
        }

    def remove(self, eid: str) -> bool:
        d = self.root / eid
        if not d.is_dir():
            return False
        shutil.rmtree(d, ignore_errors=True)
        return True

    def paths_for(self, extension_ids: list[str]) -> list[str]:
        out = []
        for eid in extension_ids or []:
            d = self.root / eid
            if d.is_dir() and (d / "manifest.json").is_file():
                out.append(str(d))
        return out
