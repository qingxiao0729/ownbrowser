"""存储管理（对应 Prism 的 profiles:storage-* / clear-cache / storage-health）。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from .store import ProfileStore

# 可以安全清理的缓存目录。Chrome 的 user-data-dir 布局是：
#   chrome-profile/GrShaderCache 等（浏览器级，顶层）
#   chrome-profile/Default/Cache 等（用户 profile 级，Default / Profile N）
TOP_CACHE_DIRS = [
    "GrShaderCache",
    "GraphiteDawnCache",
    "ShaderCache",
    "GPUPersistentCache",
]
PROFILE_CACHE_DIRS = [
    "Cache",
    "Code Cache",
    "GPUCache",
    "Service Worker/CacheStorage",
    "Service Worker/ScriptCache",
    "DawnCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
]
# 兼容旧名字
CACHE_DIRS = PROFILE_CACHE_DIRS


def _user_profile_dirs(chrome_dir: Path) -> list[Path]:
    """chrome-profile 下的用户 profile 目录（Default / Profile 1 / ...）。"""
    out = []
    try:
        for d in chrome_dir.iterdir():
            if d.is_dir() and (d.name == "Default" or d.name.startswith("Profile ")):
                out.append(d)
    except OSError:
        pass
    return out


def cache_dirs_of(chrome_dir: Path) -> list[Path]:
    """列出某个 chrome-profile 里实际存在的缓存目录。"""
    cands = [chrome_dir / rel for rel in TOP_CACHE_DIRS]
    # 旧版本只看顶层，这里也保留顶层的 profile 级名字，兼容非标准布局
    cands += [chrome_dir / rel for rel in PROFILE_CACHE_DIRS]
    for up in _user_profile_dirs(chrome_dir):
        cands += [up / rel for rel in PROFILE_CACHE_DIRS]
    return [d for d in cands if d.is_dir()]


def dir_size(path: Path) -> int:
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
    except OSError:
        pass
    return total


def overview(store: ProfileStore) -> dict[str, Any]:
    vault = store.vault
    profiles = store.list()
    items = []
    for p in profiles:
        d = store.profile_dir(p.id)
        items.append({
            "id": p.id,
            "name": p.name,
            "sizeBytes": dir_size(d),
            "chromeProfileBytes": dir_size(d / "chrome-profile"),
        })
    items.sort(key=lambda x: -(x["sizeBytes"] or 0))
    return {
        "vault": str(vault),
        "totalBytes": dir_size(vault),
        "profiles": items,
        "trashCount": len(store.list_trash()),
        "backupsCount": len(list((vault / "backups").glob("*.zip"))) if (vault / "backups").is_dir() else 0,
    }


def clear_cache(store: ProfileStore, pid: str | None = None) -> dict[str, Any]:
    """清理指定 profile（或全部）的浏览器缓存目录，返回清理掉的字节数。"""
    targets: list[Path] = []
    if pid:
        targets.append(store.chrome_profile_dir(pid))
    else:
        for p in store.list():
            targets.append(store.chrome_profile_dir(p.id))
    removed_bytes = 0
    removed_dirs = 0
    for chrome_dir in targets:
        for d in cache_dirs_of(chrome_dir):
            try:
                size = dir_size(d)
                shutil.rmtree(d, ignore_errors=True)
                # 运行中的浏览器会锁住部分文件，只统计真正删掉的部分
                left = dir_size(d) if d.exists() else 0
                removed_bytes += max(0, size - left)
                removed_dirs += 1
            except Exception:
                pass
    return {"removedBytes": removed_bytes, "removedDirs": removed_dirs}
