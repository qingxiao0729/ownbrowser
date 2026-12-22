"""内核管理：扫描 / 切换 / 回滚 / 校验 SHA-256 / 安装 / 删除 fingerprint-chromium 内核。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

from . import kernel as kernel_mod
from .paths import kernels_root


def _now_ms() -> int:
    return int(time.time() * 1000)


def _dir_size(path: Path) -> int:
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


def _kernel_id(exe_path: str) -> str:
    norm = os.path.normcase(str(Path(exe_path).resolve()))
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "").strip()).strip("-.")
    if not cleaned or cleaned in (".", ".."):
        cleaned = f"kernel-{int(time.time())}"
    return cleaned


def _safe_extract_zip(zip_path: Path, dest: Path) -> None:
    """安全解压 zip 到 dest，防止路径穿越（Zip Slip），并在 POSIX 上保留执行权限。"""
    dest_resolved = dest.resolve()
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.infolist():
            member_path = (dest_resolved / member.filename).resolve()
            if not str(member_path).startswith(str(dest_resolved) + os.sep) and member_path != dest_resolved:
                raise ValueError(f"压缩包包含非法路径: {member.filename!r}")
        zf.extractall(dest_resolved)
        if os.name != "nt":
            for member in zf.infolist():
                mode = (member.external_attr >> 16) & 0o777
                if mode:
                    target = (dest_resolved / member.filename).resolve()
                    if target.exists():
                        try:
                            os.chmod(target, mode)
                        except OSError:
                            pass


def _safe_extract_tar(tar_path: Path, dest: Path) -> None:
    """安全解压 tar / tar.gz / tar.xz / tar.bz2 到 dest，防止路径穿越与越界链接。"""
    dest_resolved = dest.resolve()
    dest_prefix = str(dest_resolved) + os.sep
    with tarfile.open(tar_path, "r:*") as tf:
        members = tf.getmembers()
        for member in members:
            name = member.name or ""
            if name.startswith("/") or name.startswith("\\"):
                raise ValueError(f"压缩包包含非法绝对路径: {name!r}")
            target = (dest_resolved / name).resolve()
            if not str(target).startswith(dest_prefix) and target != dest_resolved:
                raise ValueError(f"压缩包包含非法路径: {name!r}")
            if member.issym() or member.islnk():
                link = member.linkname or ""
                if link.startswith("/") or link.startswith("\\"):
                    raise ValueError(f"压缩包包含非法绝对链接: {name!r} -> {link!r}")
                link_base = dest_resolved if member.islnk() else target.parent
                link_target = (link_base / link).resolve()
                if not str(link_target).startswith(dest_prefix) and link_target != dest_resolved:
                    raise ValueError(f"压缩包包含越界链接: {name!r} -> {link!r}")
        tf.extractall(dest_resolved, members=members)


def _is_tar_archive(path: Path) -> bool:
    name = path.name.lower()
    return name.endswith((".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2"))


def _find_installed_exes(dest: Path) -> list[Path]:
    """查找已安装内核目录中的可执行文件；兼容跨平台归档校验。"""
    exes = kernel_mod.iter_kernel_executables(dest)
    if exes:
        return exes
    for alt in ("nt", "posix"):
        exes = kernel_mod.iter_kernel_executables(dest, platform_name=alt)
        if exes:
            return exes
    return []


def _chmod_exec(exe: Path) -> None:
    if os.name == "nt":
        return
    for target in (exe, exe.with_name("chrome_crashpad_handler")):
        if target.is_file():
            try:
                cur = target.stat().st_mode
                os.chmod(target, cur | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH | 0o755)
            except OSError:
                pass


class KernelManager:
    def __init__(self, vault: Path, kernels_dir: Path | None = None):
        self.vault = Path(vault)
        self.kernels_dir = Path(kernels_dir) if kernels_dir is not None else kernels_root()
        self.config_path = self.vault / "kernel-config.json"
        self._lock = threading.RLock()
        self._cache: dict[tuple[str, int, int], dict[str, Any]] = {}

    # ---------- 配置持久化 ----------
    def _load_config(self) -> dict[str, Any]:
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except FileNotFoundError:
            pass
        except Exception:
            pass
        return {}

    def _save_config(self, cfg: dict[str, Any]) -> None:
        self.vault.mkdir(parents=True, exist_ok=True)
        cfg["updatedAt"] = _now_ms()
        tmp = self.config_path.with_name(self.config_path.name + ".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.config_path)

    # ---------- 扫描与缓存 ----------
    def _inspect(self, exe: Path, source: str, label: str) -> dict[str, Any]:
        resolved = exe.resolve()
        st = resolved.stat()
        key = (str(resolved), int(st.st_mtime_ns), int(st.st_size))
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None:
            return dict(cached, source=source, label=label)
        info = kernel_mod.describe_kernel(str(resolved))
        switches = kernel_mod.scan_native_switches(str(resolved))
        size_bytes = _dir_size(resolved.parent) if source == "local" else int(st.st_size)
        entry = {
            "id": _kernel_id(str(resolved)),
            "label": label,
            "path": str(resolved),
            "version": info.version,
            "engine": info.engine,
            "native": info.native,
            "source": source,
            "switches": switches,
            "sizeBytes": size_bytes,
        }
        with self._lock:
            self._cache[key] = dict(entry)
        return entry

    def _scan_all(self, refresh: bool = False) -> list[dict[str, Any]]:
        if refresh:
            with self._lock:
                self._cache.clear()
        found: list[dict[str, Any]] = []
        seen: set[str] = set()
        # 1) 本地 kernels 目录
        if self.kernels_dir.is_dir():
            exes = kernel_mod.iter_kernel_executables(self.kernels_dir)
            for exe in exes:
                try:
                    norm = os.path.normcase(str(exe.resolve()))
                except OSError:
                    continue
                if norm in seen:
                    continue
                seen.add(norm)
                try:
                    rel = exe.resolve().relative_to(self.kernels_dir.resolve())
                    label = rel.parts[0] if len(rel.parts) > 1 else exe.parent.name
                except Exception:
                    label = exe.parent.name
                try:
                    found.append(self._inspect(exe, "local", label))
                except OSError:
                    continue
        # 2) 系统 Chrome / Edge
        for cand in kernel_mod._SYSTEM_CANDIDATES:
            p = Path(cand)
            if not p.is_file():
                continue
            try:
                norm = os.path.normcase(str(p.resolve()))
            except OSError:
                continue
            if norm in seen:
                continue
            seen.add(norm)
            label = f"系统 {p.stem}"
            try:
                found.append(self._inspect(p, "system", label))
            except OSError:
                continue
        found.sort(key=lambda x: (0 if x["source"] == "local" else 1, 0 if x["native"] else 1, x["label"]))
        return found

    def _resolve(self, target: str) -> dict[str, Any] | None:
        t = str(target or "").strip()
        if not t:
            return None
        items = self._scan_all(refresh=False)
        for item in items:
            if item["id"] == t or os.path.normcase(item["path"]) == os.path.normcase(str(Path(t).resolve()) if Path(t).exists() else t):
                return item
        return None

    # ---------- 公共方法 ----------
    def list(self, sessions=None, refresh: bool = False) -> dict[str, Any]:
        cfg = self._load_config()
        active_path = str(getattr(sessions, "chrome_exe", "") or cfg.get("activePath") or "")
        active_norm = os.path.normcase(str(Path(active_path).resolve())) if active_path and Path(active_path).exists() else ""
        items = self._scan_all(refresh=refresh)
        for item in items:
            item["active"] = bool(active_norm and os.path.normcase(item["path"]) == active_norm)
        return {
            "activePath": active_path,
            "previousPath": cfg.get("previousPath") or "",
            "kernelsDir": str(self.kernels_dir),
            "kernels": items,
        }

    def select(self, target: str, sessions=None) -> dict[str, Any]:
        item = self._resolve(target)
        if not item:
            raise KeyError("内核不存在")
        with self._lock:
            cfg = self._load_config()
            cur = str(getattr(sessions, "chrome_exe", "") or cfg.get("activePath") or "")
            if cur and os.path.normcase(cur) != os.path.normcase(item["path"]):
                cfg["previousPath"] = cur
            cfg["activePath"] = item["path"]
            self._save_config(cfg)
            if sessions is not None:
                sessions.set_kernel(item["path"])
        return self.list(sessions=sessions, refresh=False)

    def rollback(self, sessions=None) -> dict[str, Any]:
        with self._lock:
            cfg = self._load_config()
            prev = str(cfg.get("previousPath") or "").strip()
            if not prev or not Path(prev).is_file():
                raise ValueError("没有可回滚的上一内核")
            cur = str(getattr(sessions, "chrome_exe", "") or cfg.get("activePath") or "")
            cfg["activePath"] = prev
            cfg["previousPath"] = cur if cur and os.path.normcase(cur) != os.path.normcase(prev) else ""
            self._save_config(cfg)
            if sessions is not None:
                sessions.set_kernel(prev)
        return self.list(sessions=sessions, refresh=False)

    def verify(self, target: str, expected_sha256: str | None = None) -> dict[str, Any]:
        item = self._resolve(target)
        if not item:
            raise KeyError("内核不存在")
        exe = Path(item["path"])
        actual = kernel_mod.sha256_file(exe)
        exp = str(expected_sha256 or "").strip().lower()
        sha_match = (actual.lower() == exp) if exp else None
        switches = kernel_mod.scan_native_switches(str(exe))
        native = kernel_mod.path_has_native_switches(str(exe))
        return {
            "id": item["id"],
            "label": item["label"],
            "path": str(exe),
            "version": item["version"],
            "sha256": actual,
            "expectedSha256": exp or None,
            "shaMatch": sha_match,
            "native": native,
            "switches": switches,
            "ok": True if sha_match is None else bool(sha_match),
        }

    def install(self, src_path: str, name: str | None = None, expected_sha256: str | None = None) -> dict[str, Any]:
        src = Path(str(src_path or "").strip()).expanduser().resolve()
        if not src.exists():
            raise ValueError("源路径不存在")
        self.kernels_dir.mkdir(parents=True, exist_ok=True)
        folder = _safe_name(name or src.stem)
        dest = (self.kernels_dir / folder).resolve()
        if dest.exists():
            raise ValueError(f"目标目录已存在: {dest.name}")
        is_zip = src.is_file() and src.suffix.lower() == ".zip"
        is_tar = src.is_file() and _is_tar_archive(src)
        if is_zip or is_tar:
            exp = str(expected_sha256 or "").strip().lower()
            if exp:
                actual = kernel_mod.sha256_file(src).lower()
                if actual != exp:
                    raise ValueError(f"SHA-256 校验失败（实际 {actual[:12]}…，期望 {exp[:12]}…）")
            dest.mkdir(parents=True, exist_ok=False)
            try:
                if is_zip:
                    _safe_extract_zip(src, dest)
                else:
                    _safe_extract_tar(src, dest)
                exes = _find_installed_exes(dest)
                if not exes:
                    raise ValueError("压缩包内未找到 chrome.exe / chrome / chromium")
            except Exception:
                shutil.rmtree(dest, ignore_errors=True)
                raise
            exe = exes[0]
            _chmod_exec(exe)
        elif src.is_dir():
            if not _find_installed_exes(src):
                raise ValueError("源目录内未找到 chrome.exe / chrome / chromium")
            shutil.copytree(src, dest, dirs_exist_ok=False)
            exe = _find_installed_exes(dest)[0]
            _chmod_exec(exe)
        else:
            raise ValueError("仅支持 .zip / .tar.gz / .tar.xz 压缩包或包含 Chromium 可执行文件的目录")
        with self._lock:
            self._cache.clear()
        return self._inspect(exe, "local", folder)

    def remove(self, target: str, sessions=None) -> bool:
        item = self._resolve(target)
        if not item:
            return False
        if item["source"] != "local":
            raise ValueError("不能删除系统浏览器内核")
        cfg = self._load_config()
        active_path = str(getattr(sessions, "chrome_exe", "") or cfg.get("activePath") or "")
        if active_path and os.path.normcase(str(Path(active_path).resolve())) == os.path.normcase(item["path"]):
            raise ValueError("不能删除当前正在使用的内核，请先切换")
        kernels_resolved = self.kernels_dir.resolve()
        exe_path = Path(item["path"]).resolve()
        if not str(exe_path).startswith(str(kernels_resolved) + os.sep):
            raise ValueError("内核路径不在受管 kernels 目录下")
        # 删除 kernels/<top_folder>
        rel = exe_path.relative_to(kernels_resolved)
        top_dir = kernels_resolved / rel.parts[0]
        if top_dir == kernels_resolved:
            raise ValueError("拒绝删除整个 kernels 根目录")
        shutil.rmtree(top_dir, ignore_errors=True)
        with self._lock:
            self._cache.clear()
        return not top_dir.exists()
