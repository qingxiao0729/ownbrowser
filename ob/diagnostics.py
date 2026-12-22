"""诊断中心：崩溃历史、存储健康检查、运行会话健康检查与汇总。"""

from __future__ import annotations

import json
import os
import shutil
import time
import urllib.request
from pathlib import Path
from typing import Any

from . import storage as storage_mod
from .session import SessionManager
from .store import ProfileStore


def _now_ms() -> int:
    return int(time.time() * 1000)


def crash_history(store: ProfileStore, max_errors: int = 40) -> dict[str, Any]:
    """扫描每个 profile 下 Crashpad 崩溃转储以及 logs/*.jsonl 里的错误记录。"""
    crashes: list[dict[str, Any]] = []
    if store.root.is_dir():
        for prof_dir in sorted(store.root.iterdir(), key=lambda p: p.name):
            if not prof_dir.is_dir():
                continue
            cp = prof_dir / "chrome-profile"
            if not cp.is_dir():
                continue
            name = prof_dir.name
            pj = prof_dir / "profile.json"
            if pj.is_file():
                try:
                    name = str(json.loads(pj.read_text(encoding="utf-8")).get("name") or name)
                except Exception:
                    pass
            for sub in ("reports", "pending", "completed"):
                for dmp in cp.rglob(f"Crashpad/{sub}/*.dmp"):
                    try:
                        st = dmp.stat()
                        crashes.append({
                            "profileId": prof_dir.name,
                            "profileName": name,
                            "file": dmp.name,
                            "path": str(dmp),
                            "bucket": sub,
                            "sizeBytes": int(st.st_size),
                            "mtime": int(st.st_mtime * 1000),
                        })
                    except OSError:
                        continue
    crashes.sort(key=lambda x: -x["mtime"])

    recent_errors: list[dict[str, Any]] = []
    logs_dir = store.vault / "logs"
    if logs_dir.is_dir():
        for lf in sorted(logs_dir.glob("*.jsonl")):
            try:
                lines = lf.read_text(encoding="utf-8", errors="ignore").splitlines()
            except OSError:
                continue
            for raw in lines[-200:]:
                if not raw.strip():
                    continue
                try:
                    rec = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                outcome = str(rec.get("outcome") or rec.get("status") or "").lower()
                is_err = (
                    rec.get("ok") is False
                    or outcome in ("error", "failed", "failure", "timeout")
                    or bool(rec.get("error"))
                )
                if is_err:
                    recent_errors.append({
                        "source": lf.name,
                        "timestamp": rec.get("timestamp") or rec.get("ts") or rec.get("at"),
                        "action": rec.get("action") or rec.get("method") or rec.get("event") or "",
                        "message": str(rec.get("error") or rec.get("message") or outcome)[:300],
                    })
    recent_errors = recent_errors[-max_errors:][::-1]
    return {
        "crashes": crashes,
        "recentErrors": recent_errors,
        "totalCrashes": len(crashes),
        "totalErrors": len(recent_errors),
    }


def storage_health(store: ProfileStore) -> dict[str, Any]:
    """检查盘符、剩余空间、可写性、可回收缓存与异常 profile 目录。"""
    vault = store.vault
    vault.mkdir(parents=True, exist_ok=True)
    checks: list[dict[str, Any]] = []

    # 1) 盘符风险（Windows C 盘已知可能触发 ProcessSingleton exit 21）
    drive = os.path.splitdrive(str(vault.resolve()))[0].upper()
    if os.name == "nt" and drive == "C:":
        checks.append({
            "key": "drive",
            "label": "数据目录盘符",
            "status": "warn",
            "detail": f"当前在 {drive}，fingerprint-chromium 在部分 C 盘目录可能触发 ProcessSingleton exit 21，建议迁到非系统盘。",
        })
    else:
        checks.append({
            "key": "drive",
            "label": "数据目录盘符",
            "status": "ok",
            "detail": f"当前位于 {drive or str(vault)}。",
        })

    # 2) 磁盘可用空间
    disk = {"totalBytes": 0, "usedBytes": 0, "freeBytes": 0}
    try:
        du = shutil.disk_usage(str(vault))
        disk = {"totalBytes": int(du.total), "usedBytes": int(du.used), "freeBytes": int(du.free)}
        free_gb = du.free / (1024 ** 3)
        st = "ok" if free_gb >= 2.0 else ("warn" if free_gb >= 0.5 else "error")
        checks.append({
            "key": "disk_space",
            "label": "磁盘可用空间",
            "status": st,
            "detail": f"剩余 {free_gb:.1f} GB",
        })
    except Exception as exc:
        checks.append({
            "key": "disk_space",
            "label": "磁盘可用空间",
            "status": "warn",
            "detail": f"检测失败: {exc}",
        })

    # 3) 可写权限
    writable = False
    probe_file = vault / f".write-check-{os.getpid()}"
    try:
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
        writable = True
    except Exception:
        writable = False
    checks.append({
        "key": "writable",
        "label": "数据目录可写",
        "status": "ok" if writable else "error",
        "detail": "读写正常" if writable else "无法写入数据目录",
    })

    # 3b) POSIX 容器 /dev/shm 共享内存检查
    if os.name == "posix" and Path("/dev/shm").is_dir():
        try:
            shm = shutil.disk_usage("/dev/shm")
            total_mb = shm.total / (1024 ** 2)
            free_mb = shm.free / (1024 ** 2)
            shm_disabled = str(os.environ.get("OB_DISABLE_DEV_SHM_USAGE", "1")).strip().lower() not in ("0", "false", "no")
            shm_status = "warn" if (total_mb < 256 and not shm_disabled) else "ok"
            checks.append({
                "key": "dev_shm",
                "label": "/dev/shm 共享内存",
                "status": shm_status,
                "detail": f"总计 {total_mb:.0f} MB，可用 {free_mb:.0f} MB"
                          + ("（建议容器设置 shm_size: 1gb 或启用 OB_DISABLE_DEV_SHM_USAGE=1）" if shm_status == "warn" else ""),
            })
        except Exception:
            pass

    # 4) 缓存、孤立目录、损坏 profile.json
    reclaimable = 0
    orphan_profiles: list[str] = []
    corrupt_profiles: list[str] = []
    if store.root.is_dir():
        for d in sorted(store.root.iterdir(), key=lambda p: p.name):
            if not d.is_dir():
                continue
            pj = d / "profile.json"
            if not pj.is_file():
                orphan_profiles.append(d.name)
            else:
                try:
                    data = json.loads(pj.read_text(encoding="utf-8"))
                    if not isinstance(data, dict) or not data.get("id"):
                        corrupt_profiles.append(d.name)
                except Exception:
                    corrupt_profiles.append(d.name)
            cp = d / "chrome-profile"
            if cp.is_dir():
                for cd in storage_mod.cache_dirs_of(cp):
                    reclaimable += storage_mod.dir_size(cd)

    checks.append({
        "key": "reclaimable_cache",
        "label": "可清理缓存",
        "status": "warn" if reclaimable > 500 * 1024 * 1024 else "ok",
        "detail": f"约 {reclaimable / (1024 ** 2):.1f} MB 可安全清理",
    })
    if orphan_profiles or corrupt_profiles:
        checks.append({
            "key": "profiles_integrity",
            "label": "环境目录完整性",
            "status": "warn",
            "detail": f"孤立目录 {len(orphan_profiles)} 个，损坏配置 {len(corrupt_profiles)} 个",
        })
    else:
        checks.append({
            "key": "profiles_integrity",
            "label": "环境目录完整性",
            "status": "ok",
            "detail": "所有环境配置完整",
        })

    statuses = {c["status"] for c in checks}
    overall = "error" if "error" in statuses else ("warn" if "warn" in statuses else "ok")
    return {
        "status": overall,
        "vault": str(vault),
        "checks": checks,
        "disk": disk,
        "reclaimableCacheBytes": reclaimable,
        "orphanProfiles": orphan_profiles,
        "corruptProfiles": corrupt_profiles,
    }


def session_health(store: ProfileStore, sessions: SessionManager) -> dict[str, Any]:
    """检查运行中会话进程与 DevTools 端口可达性，以及当前内核可用性。"""
    items: list[dict[str, Any]] = []
    dead_count = 0
    running_count = 0
    for pid in list(sessions._instances):
        inst = sessions._instances.get(pid)
        if not inst:
            continue
        prof = store.get(pid)
        alive = bool(inst.proc and inst.proc.poll() is None)
        devtools_ok = False
        if alive:
            running_count += 1
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{inst.port}/json/version", timeout=1.5) as r:
                    json.load(r)
                    devtools_ok = True
            except Exception:
                devtools_ok = False
        else:
            dead_count += 1
        items.append({
            "id": pid,
            "name": prof.name if prof else pid,
            "pid": inst.proc.pid if inst.proc else None,
            "debugPort": inst.port,
            "alive": alive,
            "devtoolsOk": devtools_ok,
            "healthy": alive and devtools_ok,
        })

    k = sessions.kernel
    kernel_ok = bool(k and k.path and Path(k.path).is_file())
    overall = "ok"
    if not kernel_ok:
        overall = "error"
    elif dead_count > 0 or any(not x["healthy"] for x in items):
        overall = "warn"
    return {
        "status": overall,
        "kernel": {
            "path": k.path,
            "engine": k.engine,
            "version": k.version,
            "native": k.native,
            "exists": kernel_ok,
        },
        "runningCount": running_count,
        "deadCount": dead_count,
        "sessions": items,
    }


def summary(store: ProfileStore, sessions: SessionManager) -> dict[str, Any]:
    ch = crash_history(store)
    sh = storage_health(store)
    seh = session_health(store, sessions)
    ranks = {"ok": 0, "warn": 1, "error": 2}
    overall = max((sh["status"], seh["status"], "warn" if ch["totalCrashes"] > 0 else "ok"), key=lambda s: ranks.get(s, 0))
    return {
        "overallStatus": overall,
        "checkedAt": _now_ms(),
        "crashes": ch,
        "storage": sh,
        "sessions": seh,
    }
