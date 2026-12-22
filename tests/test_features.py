"""自检：计划任务 / 本地自动化 API / MCP 三大付费能力。"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ob.paths import TempDir

from ob.automation import AutomationApi, AutomationError, McpPermissions
from ob.mcp import McpServer
from ob.models import Profile
from ob.randomize import random_fingerprint
from ob.scheduler import (
    AuditLog,
    SchedulerManager,
    TaskStore,
    next_scheduled_run,
    validate_draft,
)
from ob.session import SessionManager
from ob.store import ProfileStore

OK = True


def check(cond, label, detail=""):
    global OK
    print(f"[{'PASS' if cond else 'FAIL'}] {label}" + (f"  — {detail}" if detail else ""))
    OK = OK and bool(cond)


def _post(url, payload, token=None):
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8") or "{}")


# ---------------------------------------------------------------- 校验规则
def test_scheduler_validation():
    good = {
        "name": "每日启动",
        "profileId": "abc-123",
        "action": "launch",
        "schedule": {"kind": "daily", "time": "09:30"},
        "enabled": True,
        "missedPolicy": "skip",
        "maxRetries": 0,
        "retryDelayMinutes": 5,
    }
    d = validate_draft(good)
    check(d["name"] == "每日启动", "校验：合法草稿通过")

    bad_cases = [
        ({**good, "name": ""}, "空 name"),
        ({**good, "name": "x" * 81}, "name 超长"),
        ({**good, "action": "restart"}, "非法 action"),
        ({**good, "schedule": {"kind": "daily", "time": "25:00"}}, "非法时间"),
        ({**good, "schedule": {"kind": "weekly", "time": "09:00", "weekdays": []}}, "weekly 空 weekdays"),
        ({**good, "schedule": {"kind": "weekly", "time": "09:00", "weekdays": [1, 1]}}, "weekdays 重复"),
        ({**good, "schedule": {"kind": "weekly", "time": "09:00", "weekdays": [7]}}, "weekday 越界"),
        ({**good, "missedPolicy": "whatever"}, "非法 missedPolicy"),
        ({**good, "maxRetries": 4}, "maxRetries 越界"),
        ({**good, "retryDelayMinutes": 0}, "retryDelayMinutes 越界"),
        ({**good, "profileId": "bad id!"}, "非法 profileId"),
        ({**good, "enabled": "yes"}, "enabled 非布尔"),
    ]
    for draft, label in bad_cases:
        try:
            validate_draft(draft)
            check(False, f"校验拒绝：{label}")
        except ValueError:
            check(True, f"校验拒绝：{label}")

    # 时间计算
    base = datetime(2026, 3, 10, 12, 0, tzinfo=datetime.now().astimezone().tzinfo)  # 周二
    n1 = next_scheduled_run({"kind": "daily", "time": "09:00"}, base)
    check(n1 is not None and n1.day == 11 and n1.hour == 9, "调度：daily 顺延到次日 09:00")
    n2 = next_scheduled_run({"kind": "daily", "time": "18:00"}, base)
    check(n2 is not None and n2.day == 10 and n2.hour == 18, "调度：daily 当天未过点则当天执行")
    # 周二 = JS 2
    n3 = next_scheduled_run({"kind": "weekly", "time": "08:00", "weekdays": [2]}, base)
    check(n3 is not None and n3.weekday() == 1 and n3.day == 17, "调度：weekly 找下一个周二")
    future = (base + timedelta(hours=1)).isoformat()
    check(next_scheduled_run({"kind": "once", "runAt": future}, base) is not None, "调度：once 在未来")
    check(next_scheduled_run({"kind": "once", "runAt": base.isoformat()}, base) is None, "调度：once 已过时间返回 None")
    return True


# ---------------------------------------------------------------- 任务存储
def test_scheduler_store_and_manager():
    class FakeSessions:
        def __init__(self):
            self.calls = []

        def launch(self, pid):
            self.calls.append(("launch", pid))
            return {"running": True}

        def close(self, pid):
            self.calls.append(("close", pid))
            return {"closed": True}

        def is_running(self, pid):
            return False

    with TempDir() as _td:
        vault = Path(_td)
        store = ProfileStore(vault / "profiles")
        prof = store.save(Profile(name="sched-test", fingerprint=random_fingerprint(seed=1)))
        ts = TaskStore(vault)
        ts.initialize()
        audit = AuditLog(vault)
        audit.initialize()
        fake = FakeSessions()
        mgr = SchedulerManager(ts, fake, audit, poll_interval_s=0.2, max_concurrent=2)

        # create / list / get / update / enable / remove
        task = mgr.create({
            "name": "每天启动", "profileId": prof.id, "action": "launch",
            "schedule": {"kind": "daily", "time": "09:00"}, "enabled": True,
            "missedPolicy": "skip", "maxRetries": 0, "retryDelayMinutes": 5,
        })
        check(bool(task["nextRunAt"]), "任务：创建后算出下次执行时间")
        check(len(mgr.list()) == 1, "任务：列表 1 条")
        check(len(mgr.profile_tasks(prof.id)) == 1, "任务：按 profile 过滤")
        upd = mgr.update(task["id"], {**task, "name": "改名了"})
        check(upd["name"] == "改名了", "任务：更新")
        off = mgr.set_enabled(task["id"], False)
        check(off["enabled"] is False and off["nextRunAt"] is None, "任务：禁用后清空 nextRunAt")
        on = mgr.set_enabled(task["id"], True)
        check(on["enabled"] is True and on["nextRunAt"], "任务：重新启用")

        # 立即执行（真实调用 sessions）
        mgr.run_now(task["id"])
        deadline = time.time() + 10
        while time.time() < deadline and ("launch", prof.id) not in fake.calls:
            time.sleep(0.05)
        check(("launch", prof.id) in fake.calls, "任务：run_now 触发 launch")
        deadline = time.time() + 10
        while time.time() < deadline and task["id"] in mgr._executing:
            time.sleep(0.05)
        stored = ts.get(task["id"])
        check(stored.get("lastOutcome") == "success", "任务：执行结果写回", str(stored.get("lastOutcome")))
        check(stored.get("lastAttempts") == 1, "任务：重试次数记录")

        # tick 触发到期任务
        mgr._active = True  # 不启动后台线程，直接驱动 tick
        due_at = (datetime.now().astimezone() - timedelta(seconds=1)).isoformat()
        # 直接改内存里 nextRunAt 模拟到期；用一个 enabled 的 daily 任务
        t2 = mgr.create({
            "name": "到点任务", "profileId": prof.id, "action": "close",
            "schedule": {"kind": "daily", "time": "23:59"}, "enabled": False,
            "missedPolicy": "skip", "maxRetries": 0, "retryDelayMinutes": 5,
        })
        ts._tasks[t2["id"]]["enabled"] = True
        ts._tasks[t2["id"]]["nextRunAt"] = due_at
        mgr.tick()
        deadline = time.time() + 10
        while time.time() < deadline and ("close", prof.id) not in fake.calls:
            time.sleep(0.05)
        check(("close", prof.id) in fake.calls, "任务：tick 触发到期任务")

        # 错过太久 → skip
        old_at = (datetime.now().astimezone() - timedelta(days=3)).isoformat()
        t3 = mgr.create({
            "name": "严重逾期", "profileId": prof.id, "action": "launch",
            "schedule": {"kind": "daily", "time": "23:59"}, "enabled": False,
            "missedPolicy": "skip", "maxRetries": 0, "retryDelayMinutes": 5,
        })
        ts._tasks[t3["id"]]["enabled"] = True
        ts._tasks[t3["id"]]["nextRunAt"] = old_at
        before_calls = len(fake.calls)
        mgr.tick()
        time.sleep(0.5)
        check(len(fake.calls) == before_calls, "任务：超过 24h 的错过不执行")
        check(ts.get(t3["id"]).get("lastOutcome") == "skipped", "任务：记为 skipped")

        # 失败 + 重试
        class FailingSessions(FakeSessions):
            def launch(self, pid):
                raise RuntimeError("boom")

        fail_store = TaskStore(vault / "v2")
        fail_store.initialize()
        fmgr = SchedulerManager(fail_store, FailingSessions(), AuditLog(vault / "v2"), poll_interval_s=1.0)
        ft = fmgr.create({
            "name": "会失败", "profileId": prof.id, "action": "launch",
            "schedule": {"kind": "daily", "time": "09:00"}, "enabled": True,
            "missedPolicy": "skip", "maxRetries": 1, "retryDelayMinutes": 1,
        })
        ft_id = ft["id"]
        fmgr._executing[ft_id] = None  # 占位，避免重复
        del fmgr._executing[ft_id]
        # 直接调用同步路径验证失败记录（用 retryDelay 1 分钟太慢，改用 0 分钟）
        ft2 = {**ft, "maxRetries": 1, "retryDelayMinutes": 0}
        fail_store._tasks[ft_id] = {**fail_store._tasks[ft_id], "retryDelayMinutes": 0}
        fmgr.execute(fail_store.get(ft_id), scheduled_at=None)
        deadline = time.time() + 10
        while time.time() < deadline and ft_id in fmgr._executing:
            time.sleep(0.05)
        done = fail_store.get(ft_id)
        check(done.get("lastOutcome") == "failure", "任务：失败记录写入", str(done.get("lastOutcome")))
        check(done.get("lastAttempts") == 2, "任务：失败后重试一次", str(done.get("lastAttempts")))

        # 删除
        mgr.remove(task["id"])
        check(len(mgr.list()) >= 1 and all(t["id"] != task["id"] for t in mgr.list()), "任务：删除")
        mgr.shutdown()
        fmgr.shutdown()

        # 审计日志有内容
        log = (vault / "logs" / "scheduler-audit.jsonl").read_text(encoding="utf-8")
        check("task-create" in log and "task-run" in log, "任务：审计日志落盘")
    return True


# ---------------------------------------------------------------- 本地自动化 API
def test_automation_api():
    with TempDir() as _td:
        vault = Path(_td)
        store = ProfileStore(vault / "profiles")
        prof = store.save(Profile(name="api-test", fingerprint=random_fingerprint(seed=2)))
        sm = SessionManager(store)
        api = AutomationApi(store, sm, vault)
        st = api.start()
        check(st["state"] == "running", "API：启动")
        check(len(api.access_token) >= 43, "API：token 长度合规", str(len(api.access_token)))
        try:
            api.start()
            check(False, "API：重复启动应报错")
        except AutomationError as exc:
            check(exc.code == "ALREADY_RUNNING", "API：重复启动报 ALREADY_RUNNING")

        base = f"http://127.0.0.1:{api.port}"
        # 无 token → 401
        code, body = _post(f"{base}/v1/call", {"jsonrpc": "2.0", "id": 1, "method": "profiles.list"})
        check(code == 401, "API：无 token 拒绝", str(code))
        # 错 token → 401
        code, _ = _post(f"{base}/v1/call", {"jsonrpc": "2.0", "id": 1, "method": "profiles.list"}, token="x" * 50)
        check(code == 401, "API：错 token 拒绝")
        # 正确 token
        code, body = _post(f"{base}/v1/call", {"jsonrpc": "2.0", "id": 1, "method": "profiles.list"},
                           token=api.access_token)
        check(code == 200 and body.get("result"), "API：profiles.list", str(body.get("result"))[:80])
        # 未知方法
        code, body = _post(f"{base}/v1/call", {"jsonrpc": "2.0", "id": 2, "method": "eval.js"},
                           token=api.access_token)
        check(body.get("error", {}).get("code") == "METHOD_NOT_ALLOWED", "API：方法白名单")
        # create
        code, body = _post(f"{base}/v1/call",
                           {"jsonrpc": "2.0", "id": 3, "method": "profiles.create",
                            "params": {"input": {"name": "API 新建"}}},
                           token=api.access_token)
        new_id = (body.get("result") or {}).get("id")
        check(bool(new_id), "API：profiles.create")
        # createBatch
        code, body = _post(f"{base}/v1/call",
                           {"jsonrpc": "2.0", "id": 4, "method": "profiles.createBatch",
                            "params": {"input": [{"name": "b1"}, {"name": "b2"}]}},
                           token=api.access_token)
        check((body.get("result") or {}).get("count") == 2, "API：profiles.createBatch")
        # status / launch / close
        code, body = _post(f"{base}/v1/call",
                           {"jsonrpc": "2.0", "id": 5, "method": "profiles.status",
                            "params": {"profileId": prof.id}},
                           token=api.access_token)
        check((body.get("result") or {}).get("running") is False, "API：profiles.status")
        api.stop()
        check(api.status()["state"] == "stopped", "API：停止")
        log = (vault / "logs" / "automation-audit.jsonl").read_text(encoding="utf-8")
        check("api-start" in log and "profiles.create" in log, "API：审计日志")
    return True


# ---------------------------------------------------------------- MCP
def test_mcp():
    with TempDir() as _td:
        vault = Path(_td)
        store = ProfileStore(vault / "profiles")
        prof = store.save(Profile(name="mcp-test", fingerprint=random_fingerprint(seed=3)))
        sm = SessionManager(store)
        ts = TaskStore(vault)
        ts.initialize()
        mgr = SchedulerManager(ts, sm, AuditLog(vault))
        perms = McpPermissions(vault)
        server = McpServer(store, sm, mgr, vault, perms)

        r = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {"protocolVersion": "2024-11-05"}})
        check(r["result"]["serverInfo"]["name"] == "ownbrowser", "MCP：initialize")
        check("tools" in r["result"]["capabilities"], "MCP：声明 tools 能力")

        r = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        check(len(r["result"]["tools"]) >= 8, "MCP：tools/list", str(len(r["result"]["tools"])))

        # 默认未授权任何环境 → profiles.list 为空
        r = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                           "params": {"name": "ob_profiles_list", "arguments": {}}})
        check(r["result"]["isError"] is False, "MCP：tools/call 返回结构")

        # 授权该环境
        perms.set_profile(prof.id, True)
        r = server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                           "params": {"name": "ob_profiles_list", "arguments": {}}})
        txt = r["result"]["content"][0]["text"]
        check(prof.id in txt, "MCP：授权后列出环境")

        # 全局开关关闭
        perms.set_policy(enabled=False)
        r = server.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                           "params": {"name": "ob_profiles_list", "arguments": {}}})
        check(r["result"]["isError"] is True, "MCP：全局关闭后拒绝")
        perms.set_policy(enabled=True)

        # 未知方法
        r = server.handle({"jsonrpc": "2.0", "id": 6, "method": "nope"})
        check(r["error"]["code"] == -32601, "MCP：未知方法 -32601")

        # 环境不存在
        r = server.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                           "params": {"name": "ob_profile_launch", "arguments": {"profileId": "nope"}}})
        check(r["result"]["isError"] is True, "MCP：环境不存在报错")

        # 创建环境需要开关
        r = server.handle({"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                           "params": {"name": "ob_scheduler_list", "arguments": {}}})
        check(r["result"]["isError"] is False, "MCP：ob_scheduler_list")

        # 计划任务工具
        draft = {
            "name": "MCP 任务", "profileId": prof.id, "action": "launch",
            "schedule": {"kind": "daily", "time": "10:00"}, "enabled": True,
            "missedPolicy": "skip", "maxRetries": 0, "retryDelayMinutes": 5,
        }
        r = server.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                           "params": {"name": "ob_scheduler_create", "arguments": {"draft": draft}}})
        check(r["result"]["isError"] is False, "MCP：ob_scheduler_create")
        r = server.handle({"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                           "params": {"name": "ob_scheduler_list", "arguments": {}}})
        check("MCP 任务" in r["result"]["content"][0]["text"], "MCP：任务创建后可见")
        for t in mgr.list():
            mgr.remove(t["id"])
    return True


# ---------------------------------------------------------------- 控制台 API
def test_server_endpoints():
    with TempDir() as _td:
        vault = Path(_td)
        store = ProfileStore(vault / "profiles")
        sm = SessionManager(store)
        from ob.server import create_server
        srv = create_server(store, sm, host="127.0.0.1", port=0)
        host, port = srv.server_address[:2]
        base = f"http://{host}:{port}"
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            def get(p):
                with urllib.request.urlopen(base + p, timeout=10) as r:
                    return json.load(r)

            h = get("/api/scheduler/status")
            check(h.get("ok") is True and "pollIntervalSeconds" in h, "HTTP：scheduler/status")
            h = get("/api/scheduler/tasks")
            check(h.get("ok") is True and h["tasks"] == [], "HTTP：scheduler/tasks")
            h = get("/api/automation/status")
            check(h["status"]["state"] == "stopped", "HTTP：automation/status")
            h = get("/api/mcp/permissions")
            check("enabled" in h["policy"], "HTTP：mcp/permissions")

            # 新建 profile 后建任务
            profs = get("/api/profiles")["profiles"]
            pid = profs[0]["id"]
            code, body = _post(f"{base}/api/scheduler/tasks", {
                "name": "HTTP 任务", "profileId": pid, "action": "launch",
                "schedule": {"kind": "daily", "time": "09:00"}, "enabled": True,
                "missedPolicy": "skip", "maxRetries": 0, "retryDelayMinutes": 5,
            })
            check(code == 201 and body["task"]["name"] == "HTTP 任务", "HTTP：创建计划任务")
            tid = body["task"]["id"]
            code, body = _post(f"{base}/api/scheduler/tasks/{tid}/disable", {})
            check(code == 200 and body["task"]["enabled"] is False, "HTTP：禁用计划任务")
            code, body = _post(f"{base}/api/scheduler/tasks/{tid}/enable", {})
            check(code == 200 and body["task"]["enabled"] is True, "HTTP：启用计划任务")
            # 启动自动化 API
            code, body = _post(f"{base}/api/automation/start", {})
            check(code == 200 and len(body["accessToken"]) >= 43, "HTTP：启动自动化 API")
            code, body = _post(f"{base}/api/automation/start", {})
            check(code == 409, "HTTP：重复启动 409")
            token = body.get("accessToken") or ""
            code, body = _post(f"{base}/api/automation/stop", {})
            check(code == 200 and body["status"]["state"] == "stopped", "HTTP：停止自动化 API")
            # MCP 授权
            code, body = _post(f"{base}/api/mcp/profiles/{pid}", {"enabled": True})
            check(code == 200 and body["policy"]["profiles"][pid] is True, "HTTP：MCP 环境授权")
        finally:
            srv.shutdown()
            srv.server_close()
            try:
                srv.app_state.scheduler.shutdown()
            except Exception:
                pass
            sm.close_all()
    return True


def main() -> int:
    test_scheduler_validation()
    print()
    test_scheduler_store_and_manager()
    print()
    test_automation_api()
    print()
    test_mcp()
    print()
    test_server_endpoints()
    print("\n" + ("全部通过" if OK else "存在失败"))
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
