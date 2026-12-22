"""计划任务（对应 Prism Pro 的「计划任务」付费能力）：定时启动 / 关闭环境。

模型与校验规则参考 Prism：
  - 每个任务绑定一个 profile 和一个动作（launch / close）
  - 调度：once（一次性）、daily（每天）、weekly（每周指定星期几）
  - missedPolicy：应用关闭期间错过时间的处理（run_once = 补跑一次，skip = 跳过）
  - 重试：maxRetries 0..3、retryDelayMinutes 1..60
  - 最大并发：1..5（默认 2），轮询间隔 15s
  - 落盘：tasks.json（带 .backup，写前备份），审计：scheduler-audit.jsonl
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
POLL_INTERVAL_MS = 15_000
MAX_MISSED_AGE_MS = 24 * 60 * 60 * 1000
MISSED_SKIP_GRACE_MS = 5 * 60 * 1000
MAX_TASKS = 500


def _now() -> datetime:
    return datetime.now().astimezone()


def _local_tz_name() -> str:
    tz = datetime.now().astimezone().tzinfo
    name = getattr(tz, "key", None) or getattr(tz, "zone", None)
    if name:
        return str(name)
    return "Etc/UTC"


def _parse_dt(value: str) -> datetime:
    """解析 ISO 时间；naive 视作本地时间，统一返回带时区的本地时间。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("时间格式无效")
    dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.astimezone()


def _iso(dt: datetime) -> str:
    return dt.astimezone().isoformat()


def _valid_schedule(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    kind = value.get("kind")
    if kind == "once":
        try:
            _parse_dt(value.get("runAt", ""))
            return True
        except Exception:
            return False
    if kind in ("daily", "weekly"):
        t = value.get("time")
        if not isinstance(t, str) or not TIME_PATTERN.match(t):
            return False
        if kind == "daily":
            return True
        wd = value.get("weekdays")
        return (
            isinstance(wd, list)
            and 0 < len(wd) <= 7
            and len(set(wd)) == len(wd)
            and all(isinstance(d, int) and 0 <= d <= 6 for d in wd)
        )
    return False


def validate_draft(value: Any) -> dict[str, Any]:
    """校验并归一化任务草稿（严格按 Prism 的规则）。"""
    if not isinstance(value, dict):
        raise ValueError("计划任务配置无效")
    name = value.get("name")
    profile_id = value.get("profileId")
    action = value.get("action")
    schedule = value.get("schedule")
    enabled = value.get("enabled")
    missed = value.get("missedPolicy")
    max_retries = value.get("maxRetries")
    retry_delay = value.get("retryDelayMinutes")

    ok = (
        isinstance(name, str)
        and bool(name.strip())
        and len(name.strip()) <= 80
        and isinstance(profile_id, str)
        and re.match(r"^[A-Za-z0-9-]{1,100}$", profile_id) is not None
        and action in ("launch", "close")
        and _valid_schedule(schedule)
        and isinstance(enabled, bool)
        and missed in ("run_once", "skip")
        and isinstance(max_retries, int)
        and not isinstance(max_retries, bool)
        and 0 <= max_retries <= 3
        and isinstance(retry_delay, int)
        and not isinstance(retry_delay, bool)
        and 1 <= retry_delay <= 60
    )
    if not ok:
        raise ValueError("计划任务配置无效")
    return {
        "name": name.strip(),
        "profileId": profile_id,
        "action": action,
        "schedule": copy.deepcopy(schedule),
        "enabled": enabled,
        "missedPolicy": missed,
        "maxRetries": max_retries,
        "retryDelayMinutes": retry_delay,
    }


def next_scheduled_run(schedule: dict[str, Any], after: datetime) -> datetime | None:
    """计算 after 之后的下一个执行时间（本地时区）。对应 Prism 的 nextScheduledRun。"""
    kind = schedule.get("kind")
    if kind == "once":
        run_at = _parse_dt(schedule["runAt"])
        return run_at if run_at > after else None
    hh, mm = (int(x) for x in schedule["time"].split(":"))
    for offset in range(0, 9):
        candidate = (after + timedelta(days=offset)).replace(
            hour=hh, minute=mm, second=0, microsecond=0
        )
        if candidate <= after:
            continue
        if kind == "daily":
            return candidate
        # JS getDay(): 0=Sunday .. 6=Saturday；Python weekday(): 0=Monday .. 6=Sunday
        js_day = (candidate.weekday() + 1) % 7
        if js_day in schedule.get("weekdays", []):
            return candidate
    return None


def _validate_stored(task: Any) -> dict[str, Any]:
    if not isinstance(task, dict):
        raise ValueError("计划任务文件包含无效记录")
    draft = validate_draft(task)
    tid = task.get("id")
    if not isinstance(tid, str) or not re.match(r"^[a-f\d-]{36}$", tid, re.I):
        raise ValueError("计划任务文件包含无效记录")
    for key in ("timezone", "createdAt", "updatedAt"):
        if not isinstance(task.get(key), str) or not task[key]:
            raise ValueError("计划任务文件包含无效记录")
    for key in ("nextRunAt", "lastRunAt"):
        v = task.get(key)
        if v is not None:
            if not isinstance(v, str):
                raise ValueError("计划任务文件包含无效记录")
            try:
                _parse_dt(v)
            except Exception:
                raise ValueError("计划任务文件包含无效记录")
    if task.get("lastOutcome") not in (None, "success", "failure", "skipped"):
        raise ValueError("计划任务文件包含无效记录")
    if task.get("lastAttempts") is not None and (
        not isinstance(task["lastAttempts"], int) or task["lastAttempts"] < 0
    ):
        raise ValueError("计划任务文件包含无效记录")
    return {**draft, **task, "schedule": copy.deepcopy(draft["schedule"])}


class TaskStore:
    def __init__(self, vault: Path, now=_now):
        self.vault = Path(vault)
        self.now = now
        self.path = self.vault / "scheduler" / "tasks.json"
        self.backup_path = self.path.with_name(self.path.name + ".backup")
        self._tasks: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def initialize(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self._load(self.path)
                return
            except FileNotFoundError:
                try:
                    self._load(self.backup_path)
                    self._persist(backup_existing=False)
                    return
                except FileNotFoundError:
                    self._persist(backup_existing=False)
                    return
            except Exception:
                self._load(self.backup_path)
                self._persist(backup_existing=False)

    def _load(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schemaVersion") != 1 or not isinstance(data.get("tasks"), list):
            raise ValueError("计划任务文件格式无效")
        tasks = [_validate_stored(t) for t in data["tasks"]]
        if len(tasks) > MAX_TASKS:
            raise ValueError("计划任务文件格式无效")
        if len({t["id"] for t in tasks}) != len(tasks):
            raise ValueError("计划任务 ID 重复")
        self._tasks = {t["id"]: t for t in tasks}

    def _persist(self, backup_existing: bool = True) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if backup_existing and self.path.exists():
            try:
                shutil.copyfile(self.path, self.backup_path)
            except Exception:
                pass
        tmp = self.path.with_name(self.path.name + ".tmp")
        data = {"schemaVersion": 1, "tasks": self.list()}
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---------- CRUD ----------
    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            items = sorted(
                self._tasks.values(),
                key=lambda t: (t.get("nextRunAt") or "z", t.get("createdAt", "")),
            )
            return [copy.deepcopy(t) for t in items]

    def get(self, tid: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(tid)
            if not task:
                raise KeyError("计划任务不存在")
            return copy.deepcopy(task)

    def create(self, draft: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            d = validate_draft(draft)
            now = self.now()
            nxt = next_scheduled_run(d["schedule"], now) if d["enabled"] else None
            if d["enabled"] and nxt is None:
                raise ValueError("启用的一次性任务必须安排在未来")
            ts = _iso(now)
            task = {
                **d,
                "id": str(uuid.uuid4()),
                "timezone": _local_tz_name(),
                "createdAt": ts,
                "updatedAt": ts,
                "nextRunAt": _iso(nxt) if nxt else None,
            }
            self._tasks[task["id"]] = task
            self._persist()
            return copy.deepcopy(task)

    def update(self, tid: str, draft: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cur = self._tasks.get(tid)
            if not cur:
                raise KeyError("计划任务不存在")
            d = validate_draft({**draft, "id": tid})
            now = self.now()
            nxt = next_scheduled_run(d["schedule"], now) if d["enabled"] else None
            if d["enabled"] and nxt is None:
                raise ValueError("启用的一次性任务必须安排在未来")
            task = {
                **cur,
                **d,
                "timezone": _local_tz_name(),
                "updatedAt": _iso(now),
                "nextRunAt": _iso(nxt) if nxt else None,
            }
            self._tasks[tid] = task
            self._persist()
            return copy.deepcopy(task)

    def remove(self, tid: str) -> None:
        with self._lock:
            if tid not in self._tasks:
                raise KeyError("计划任务不存在")
            del self._tasks[tid]
            self._persist()

    def record_result(
        self,
        tid: str,
        *,
        outcome: str,
        message: str,
        attempts: int,
        scheduled_at: datetime | None,
        disable: bool = False,
        advance_schedule: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            cur = self._tasks.get(tid)
            if not cur:
                raise KeyError("计划任务不存在")
            now = self.now()
            enabled = False if disable else cur["enabled"]
            nxt: datetime | None = None
            if enabled and advance_schedule:
                base = now
                if scheduled_at:
                    base = max(now, scheduled_at)
                elif cur.get("nextRunAt"):
                    try:
                        base = max(now, _parse_dt(cur["nextRunAt"]))
                    except Exception:
                        base = now
                nxt = next_scheduled_run(cur["schedule"], base)
            task = {
                **cur,
                "enabled": bool(enabled and nxt is not None),
                "nextRunAt": _iso(nxt) if nxt else None,
                "lastRunAt": _iso(now),
                "lastOutcome": outcome,
                "lastMessage": message[:500],
                "lastAttempts": attempts,
                "updatedAt": _iso(now),
            }
            self._tasks[tid] = task
            self._persist()
            return copy.deepcopy(task)


class AuditLog:
    def __init__(self, vault: Path):
        self.path = Path(vault) / "logs" / "scheduler-audit.jsonl"
        self._lock = threading.Lock()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self.path.exists() and self.path.stat().st_size >= 10 * 1024 * 1024:
                os.replace(self.path, self.path.with_name(self.path.name + ".previous"))
        except Exception:
            pass
        try:
            self.path.touch()
        except Exception:
            pass

    def record(self, event: dict[str, Any]) -> None:
        safe = {"schemaVersion": 1, "occurredAt": _iso(_now()), **event}
        try:
            with self._lock:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(safe, ensure_ascii=False) + "\n")
        except Exception:
            pass


class SchedulerManager:
    def __init__(
        self,
        store: TaskStore,
        sessions,
        audit: AuditLog | None = None,
        poll_interval_s: float = POLL_INTERVAL_MS / 1000.0,
        max_concurrent: int = 2,
        now=_now,
    ):
        if not isinstance(max_concurrent, int) or not (1 <= max_concurrent <= 5):
            raise ValueError("计划任务并发数必须在 1 到 5 之间")
        self.store = store
        self.sessions = sessions
        self.audit = audit
        self.now = now
        self.poll_interval_s = poll_interval_s
        self.max_concurrent = max_concurrent
        self._executing: dict[str, threading.Thread] = {}
        self._active = False
        self._stop = threading.Event()
        self._timer: threading.Thread | None = None

    # ---------- 生命周期 ----------
    def start(self) -> None:
        self.store.initialize()
        if self.audit:
            self.audit.initialize()
        if self._active:
            return
        self._active = True
        self._stop.clear()
        self._timer = threading.Thread(target=self._loop, args=(0.0,), name="ob-scheduler", daemon=True)
        self._timer.start()

    def _loop(self, initial: float) -> None:
        self._stop.wait(initial)
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                pass
            self._stop.wait(self.poll_interval_s)

    def shutdown(self) -> None:
        self._active = False
        self._stop.set()
        for t in list(self._executing.values()):
            t.join(timeout=2.0)

    # ---------- 操作 ----------
    def list(self) -> list[dict[str, Any]]:
        return self.store.list()

    def profile_tasks(self, profile_id: str) -> list[dict[str, Any]]:
        return [t for t in self.store.list() if t["profileId"] == profile_id]

    def create(self, draft: dict[str, Any]) -> dict[str, Any]:
        task = self.store.create(draft)
        self._audit("task-create", "success", task_id=task["id"], profile_id=task["profileId"])
        return task

    def update(self, tid: str, draft: dict[str, Any]) -> dict[str, Any]:
        self._assert_not_executing(tid)
        task = self.store.update(tid, draft)
        self._audit("task-update", "success", task_id=tid, profile_id=task["profileId"])
        return task

    def set_enabled(self, tid: str, enabled: bool) -> dict[str, Any]:
        self._assert_not_executing(tid)
        cur = self.store.get(tid)
        task = self.store.update(tid, {**cur, "enabled": bool(enabled)})
        self._audit("task-enable" if enabled else "task-disable", "success", task_id=tid, profile_id=task["profileId"])
        return task

    def remove(self, tid: str) -> None:
        self._assert_not_executing(tid)
        task = self.store.get(tid)
        self.store.remove(tid)
        self._audit("task-remove", "success", task_id=tid, profile_id=task["profileId"])

    def run_now(self, tid: str) -> dict[str, Any]:
        if len(self._executing) >= self.max_concurrent and tid not in self._executing:
            raise RuntimeError(f"已有 {self.max_concurrent} 个计划任务正在执行，请稍后重试")
        task = self.store.get(tid)
        self.execute(task, scheduled_at=None)
        return task

    # ---------- 轮询 ----------
    def tick(self) -> None:
        if not self._active:
            return
        now = self.now()
        for task in self.store.list():
            tid = task["id"]
            nxt = task.get("nextRunAt")
            if not task.get("enabled") or not nxt or tid in self._executing:
                continue
            try:
                due = _parse_dt(nxt) <= now
            except Exception:
                due = False
            if not due:
                continue
            scheduled = _parse_dt(nxt)
            missed_ms = (now - scheduled).total_seconds() * 1000.0
            if missed_ms > MAX_MISSED_AGE_MS or (
                task["missedPolicy"] == "skip" and missed_ms > MISSED_SKIP_GRACE_MS
            ):
                self.store.record_result(
                    tid,
                    outcome="skipped",
                    message="设备离线或应用关闭期间错过执行时间",
                    attempts=0,
                    scheduled_at=scheduled,
                    disable=task["schedule"]["kind"] == "once",
                    advance_schedule=True,
                )
                self._audit("task-skip", "skipped", task_id=tid, profile_id=task["profileId"], detail="missed schedule")
                continue
            if len(self._executing) >= self.max_concurrent:
                break
            self.execute(task, scheduled_at=scheduled)

    def execute(self, task: dict[str, Any], scheduled_at: datetime | None) -> None:
        tid = task["id"]
        if tid in self._executing:
            return

        def run() -> None:
            try:
                _run_attempts()
            finally:
                self._executing.pop(tid, None)

        def _run_attempts() -> None:
            last_error: Exception | None = None
            attempts = 0
            for attempt in range(1, task["maxRetries"] + 2):
                attempts = attempt
                try:
                    if task["action"] == "launch":
                        self.sessions.launch(task["profileId"])
                    else:
                        self.sessions.close(task["profileId"])
                    self.store.record_result(
                        tid,
                        outcome="success",
                        message="环境已启动" if task["action"] == "launch" else "环境已关闭",
                        attempts=attempt,
                        scheduled_at=scheduled_at,
                        disable=scheduled_at is not None and task["schedule"]["kind"] == "once",
                        advance_schedule=scheduled_at is not None,
                    )
                    self._audit(
                        "task-run", "success", task_id=tid, profile_id=task["profileId"], attempt=attempt
                    )
                    return
                except Exception as exc:  # noqa: BLE001
                    last_error = exc
                    self._audit(
                        "task-run",
                        "failure",
                        task_id=tid,
                        profile_id=task["profileId"],
                        attempt=attempt,
                        detail=str(exc)[:300],
                    )
                    if attempt <= task["maxRetries"] and not self._stop.wait(task["retryDelayMinutes"] * 60):
                        continue
                    break
            try:
                self.store.record_result(
                    tid,
                    outcome="failure",
                    message=str(last_error) if last_error else "执行失败",
                    attempts=attempts,
                    scheduled_at=scheduled_at,
                    disable=scheduled_at is not None and task["schedule"]["kind"] == "once",
                    advance_schedule=scheduled_at is not None,
                )
            except Exception:
                pass

        t = threading.Thread(target=run, name=f"ob-task-{tid[:8]}", daemon=True)
        self._executing[tid] = t
        t.start()

    # ---------- 辅助 ----------
    def _assert_not_executing(self, tid: str) -> None:
        if tid in self._executing:
            raise RuntimeError("该计划任务正在执行，请稍后再操作")

    def _audit(self, action: str, outcome: str, **kw: Any) -> None:
        if self.audit:
            self.audit.record({"action": action, "outcome": outcome, **kw})

    def status(self) -> dict[str, Any]:
        return {
            "active": self._active,
            "pollIntervalSeconds": self.poll_interval_s,
            "maxConcurrent": self.max_concurrent,
            "executing": list(self._executing),
        }
