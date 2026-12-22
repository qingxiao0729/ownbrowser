"""MCP（Model Context Protocol）服务：把指纹浏览器变成 AI 可控的工具集。

两种入口：
  1) stdio：`python -m ob mcp`，供 AI 客户端直接拉起（对应 Prism 的「本地 AI · MCP」）
  2) HTTP：由 automation api 的 /v1/call 里 mcp.* 方法代理（可选）

协议：JSON-RPC 2.0 over stdio，方法：initialize / tools/list / tools/call。
方法名与 Prism 对齐：mcp.profiles.* / mcp.pages.* / mcp.network.*（计划任务用 mcp.scheduler.*）
"""

from __future__ import annotations

import json
import sys
import threading
import time
import uuid
from typing import Any

from . import __version__
from .automation import AutomationError, McpPermissions
from .pages import PageController, PageError

PROTOCOL_VERSION = "2024-11-05"

METHOD_ACTIONS = {
    "mcp.profiles.list": "profiles-list",
    "mcp.profiles.status": "profile-status",
    "mcp.profiles.launch": "profile-launch",
    "mcp.profiles.close": "profile-close",
    "mcp.profiles.create": "profile-create",
    "mcp.pages.open": "page-open",
    "mcp.pages.read": "page-read",
    "mcp.pages.text": "page-text",
    "mcp.pages.attribute": "page-attribute",
    "mcp.pages.markdown": "page-markdown",
    "mcp.pages.table": "page-table",
    "mcp.pages.list": "pages-list",
    "mcp.pages.find": "page-find",
    "mcp.pages.schema": "page-schema",
    "mcp.pages.navigate": "page-navigate",
    "mcp.pages.reload": "page-reload",
    "mcp.pages.hover": "page-hover",
    "mcp.pages.click": "page-click",
    "mcp.pages.type": "page-type",
    "mcp.pages.setChecked": "page-set-checked",
    "mcp.pages.selectOption": "page-select-option",
    "mcp.pages.screenshot": "page-screenshot",
    "mcp.pages.fullScreenshot": "page-full-screenshot",
    "mcp.pages.waitElement": "page-wait-element",
    "mcp.pages.waitText": "page-wait-text",
    "mcp.pages.waitUrl": "page-wait-url",
    "mcp.pages.waitStable": "page-wait-stable",
    "mcp.network.list": "network-list",
    "mcp.network.offline": "network-offline",
    "mcp.network.get": "network-get",
    "mcp.network.harStart": "network-har-start",
    "mcp.network.harStop": "network-har-stop",
    "mcp.pages.back": "page-back",
    "mcp.pages.forward": "page-forward",
    "mcp.pages.scrollIntoView": "page-scroll-into-view",
    "mcp.pages.scroll": "page-scroll",
    "mcp.pages.rect": "page-rect",
    "mcp.pages.clickPoint": "page-click-point",
    "mcp.pages.clickAndHold": "page-click-and-hold",
    "mcp.pages.drag": "page-drag",
    "mcp.pages.key": "page-key",
    "mcp.pages.keys": "page-keys",
    "mcp.pages.dialog": "page-dialog",
    "mcp.pages.setInputFiles": "page-set-input-files",
    "mcp.pages.targets": "page-targets",
    "mcp.pages.wait": "page-wait",
    "mcp.pages.waitDownload": "page-wait-download",
    "mcp.pages.clickAndWait": "page-click-and-wait",
    "mcp.pages.select": "page-select",
    "mcp.profiles.createBatch": "profiles-create-batch",
    "mcp.tasks.list": "tasks-list",
    "mcp.tasks.create": "task-create",
    "mcp.tasks.close": "task-close",
    "mcp.scheduler.list": "scheduler-list",
    "mcp.scheduler.create": "scheduler-create",
    "mcp.scheduler.remove": "scheduler-remove",
    "mcp.session.start": "session-start",
    "mcp.session.stop": "session-stop",
    "mcp.session.list": "session-list",
}

TOOLS = [
    {
        "name": "ob_profiles_list",
        "description": "列出所有指纹环境（profile）",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "ob_profile_launch",
        "description": "启动指定指纹环境",
        "inputSchema": {
            "type": "object",
            "properties": {"profileId": {"type": "string"}},
            "required": ["profileId"],
        },
    },
    {
        "name": "ob_profile_close",
        "description": "关闭指定指纹环境",
        "inputSchema": {
            "type": "object",
            "properties": {"profileId": {"type": "string"}},
            "required": ["profileId"],
        },
    },
    {
        "name": "ob_pages_snapshot",
        "description": "读取当前页面可交互元素快照（含 ref，可用于 click/type）",
        "inputSchema": {
            "type": "object",
            "properties": {"profileId": {"type": "string"}},
            "required": ["profileId"],
        },
    },
    {
        "name": "ob_pages_navigate",
        "description": "在当前页面导航到 URL",
        "inputSchema": {
            "type": "object",
            "properties": {"profileId": {"type": "string"}, "url": {"type": "string"}},
            "required": ["profileId", "url"],
        },
    },
    {
        "name": "ob_pages_click",
        "description": "点击页面元素（ref 来自 snapshot）",
        "inputSchema": {
            "type": "object",
            "properties": {"profileId": {"type": "string"}, "ref": {"type": "string"}},
            "required": ["profileId", "ref"],
        },
    },
    {
        "name": "ob_pages_type",
        "description": "在输入框输入文本",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profileId": {"type": "string"},
                "ref": {"type": "string"},
                "text": {"type": "string"},
            },
            "required": ["profileId", "ref", "text"],
        },
    },
    {
        "name": "ob_pages_read_text",
        "description": "读取页面或指定元素的文本",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profileId": {"type": "string"},
                "ref": {"type": "string"},
                "maxChars": {"type": "integer"},
            },
            "required": ["profileId"],
        },
    },
    {
        "name": "ob_pages_screenshot",
        "description": "页面截图（base64 PNG）",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profileId": {"type": "string"},
                "fullPage": {"type": "boolean"},
            },
            "required": ["profileId"],
        },
    },
    {
        "name": "ob_pages_markdown",
        "description": "把页面内容读成 Markdown",
        "inputSchema": {
            "type": "object",
            "properties": {"profileId": {"type": "string"}, "maxChars": {"type": "integer"}},
            "required": ["profileId"],
        },
    },
    {
        "name": "ob_pages_find",
        "description": "在页面中查找文本，返回命中片段",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profileId": {"type": "string"},
                "query": {"type": "string"},
                "maxResults": {"type": "integer"},
            },
            "required": ["profileId", "query"],
        },
    },
    {
        "name": "ob_pages_wait",
        "description": "等待页面稳定（DOM 静止 + 加载完成）",
        "inputSchema": {
            "type": "object",
            "properties": {"profileId": {"type": "string"}, "timeoutMs": {"type": "integer"}},
            "required": ["profileId"],
        },
    },
    {
        "name": "ob_profile_status",
        "description": "查看指定环境是否在运行",
        "inputSchema": {
            "type": "object",
            "properties": {"profileId": {"type": "string"}},
            "required": ["profileId"],
        },
    },
    {
        "name": "ob_pages_hover",
        "description": "把鼠标悬停在页面元素上",
        "inputSchema": {
            "type": "object",
            "properties": {"profileId": {"type": "string"}, "ref": {"type": "string"}},
            "required": ["profileId", "ref"],
        },
    },
    {
        "name": "ob_pages_select",
        "description": "设置下拉框的选中项",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profileId": {"type": "string"},
                "ref": {"type": "string"},
                "values": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["profileId", "ref", "values"],
        },
    },
    {
        "name": "ob_network_list",
        "description": "列出页面网络请求",
        "inputSchema": {
            "type": "object",
            "properties": {"profileId": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["profileId"],
        },
    },
    {
        "name": "ob_scheduler_list",
        "description": "列出计划任务",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "ob_scheduler_create",
        "description": "创建计划任务（定时启动/关闭环境）",
        "inputSchema": {
            "type": "object",
            "properties": {"draft": {"type": "object"}},
            "required": ["draft"],
        },
    },
]


def _extra_tool(name: str, desc: str, props: dict[str, str], required: list[str] | None = None) -> dict:
    type_map = {"str": "string", "int": "integer", "bool": "boolean", "obj": "object", "arr": "array"}
    return {
        "name": name,
        "description": desc,
        "inputSchema": {
            "type": "object",
            "properties": {k: {"type": type_map[v]} for k, v in props.items()},
            "required": list(required or ["profileId"]),
        },
    }


TOOLS.extend([
    _extra_tool("ob_pages_back", "后退", {"profileId": "str"}),
    _extra_tool("ob_pages_forward", "前进", {"profileId": "str"}),
    _extra_tool("ob_pages_scroll", "滚动页面", {"profileId": "str", "x": "int", "y": "int"}),
    _extra_tool("ob_pages_scroll_into_view", "滚动到元素", {"profileId": "str", "ref": "str"}, ["profileId", "ref"]),
    _extra_tool("ob_pages_rect", "取元素位置尺寸", {"profileId": "str", "ref": "str"}, ["profileId", "ref"]),
    _extra_tool("ob_pages_click_point", "按坐标点击", {"profileId": "str", "x": "int", "y": "int"}, ["profileId", "x", "y"]),
    _extra_tool("ob_pages_drag", "拖拽", {"profileId": "str", "x1": "int", "y1": "int", "x2": "int", "y2": "int"}, ["profileId", "x1", "y1", "x2", "y2"]),
    _extra_tool("ob_pages_keys", "按组合键", {"profileId": "str", "shortcut": "str"}, ["profileId", "shortcut"]),
    _extra_tool("ob_pages_key", "按单个键", {"profileId": "str", "key": "str"}, ["profileId", "key"]),
    _extra_tool("ob_pages_dialog", "处理 JS 对话框", {"profileId": "str", "accept": "bool", "promptText": "str"}),
    _extra_tool("ob_pages_targets", "列出浏览器目标", {"profileId": "str"}),
    _extra_tool("ob_network_get", "取单个请求详情", {"profileId": "str", "id": "str", "includeBody": "bool"}, ["profileId", "id"]),
    _extra_tool("ob_network_har_start", "开始 HAR 记录", {"profileId": "str"}),
    _extra_tool("ob_network_har_stop", "结束 HAR 记录并返回条目", {"profileId": "str"}),
    _extra_tool("ob_session_start", "创建并开始一个 MCP 会话", {"name": "str", "profileIds": "arr"}, []),
    _extra_tool("ob_session_stop", "结束指定 MCP 会话", {"sessionId": "str"}, ["sessionId"]),
    _extra_tool("ob_session_list", "列出全部 MCP 会话及任务记录", {}, []),
])


class McpSessionStore:
    """MCP 会话级管理：持久化到 <vault>/mcp/sessions.json。"""

    def __init__(self, vault):
        from pathlib import Path
        self.vault = Path(vault)
        self.path = self.vault / "mcp" / "sessions.json"
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        with self._lock:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("sessions"), list):
                    for s in data["sessions"]:
                        if isinstance(s, dict) and s.get("id"):
                            self._sessions[str(s["id"])] = s
            except FileNotFoundError:
                pass
            except Exception:
                pass

    def _save(self) -> None:
        import os
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            payload = {"schemaVersion": 1, "sessions": list(self._sessions.values())}
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    def start(self, name: str = "", profile_ids: list[str] | None = None) -> dict[str, Any]:
        with self._lock:
            sid = str(uuid.uuid4())
            now = int(time.time() * 1000)
            rec = {
                "id": sid,
                "name": str(name or "").strip() or f"会话 {sid[:8]}",
                "profileIds": [str(x) for x in (profile_ids or []) if x],
                "status": "active",
                "startedAt": now,
                "endedAt": None,
                "tasks": [],
            }
            self._sessions[sid] = rec
            self._save()
            return dict(rec, tasks=list(rec["tasks"]))

    def stop(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            sid = str(session_id or "")
            rec = self._sessions.get(sid)
            if not rec:
                raise KeyError("MCP 会话不存在")
            rec["status"] = "stopped"
            rec["endedAt"] = int(time.time() * 1000)
            self._save()
            return dict(rec, tasks=list(rec["tasks"]))

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [dict(s, tasks=list(s.get("tasks") or [])) for s in self._sessions.values()]
            items.sort(key=lambda x: -(x.get("startedAt") or 0))
            return items

    def record_task(self, session_id: str, method: str, profile_id: str | None = None,
                    ok: bool = True, detail: str = "") -> None:
        with self._lock:
            rec = self._sessions.get(str(session_id or ""))
            if not rec:
                return
            tasks = rec.setdefault("tasks", [])
            tasks.append({
                "at": int(time.time() * 1000),
                "method": str(method),
                "profileId": profile_id or "",
                "ok": bool(ok),
                "detail": str(detail or "")[:200],
            })
            if len(tasks) > 100:
                rec["tasks"] = tasks[-100:]
            self._save()


class McpServer:
    def __init__(self, store, sessions, scheduler, vault, permissions: McpPermissions | None = None,
                 session_store: McpSessionStore | None = None):
        self.store = store
        self.sessions = sessions
        self.scheduler = scheduler
        self.vault = vault
        self.permissions = permissions or McpPermissions(vault)
        self.sessions_store = session_store or McpSessionStore(vault)
        self.initialized = False

    # ---------- 连接 ----------
    def _controller(self, profile_id: str) -> PageController:
        if not isinstance(profile_id, str) or not profile_id:
            raise AutomationError("INVALID_PARAMS", "环境 ID 无效")
        if not self.store.get(profile_id):
            raise AutomationError("NOT_FOUND", "环境不存在")
        if not self.permissions.enabled(profile_id):
            raise AutomationError("NOT_ALLOWED", "该环境未授权 MCP 控制（在设置里开启对应环境）")
        return PageController(self.sessions, profile_id)

    # ---------- 调用 ----------
    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        params = params or {}
        policy = self.permissions.get_policy()
        if not policy.get("enabled", True):
            raise AutomationError("MCP_GLOBAL_DISABLED", "MCP 全局开关已关闭")
        if method not in METHOD_ACTIONS:
            raise AutomationError("METHOD_NOT_ALLOWED", "MCP 方法不在白名单中")

        if method == "mcp.session.start":
            return self.sessions_store.start(
                name=str(params.get("name") or ""),
                profile_ids=params.get("profileIds") if isinstance(params.get("profileIds"), list) else None,
            )
        if method == "mcp.session.stop":
            try:
                return self.sessions_store.stop(str(params.get("sessionId") or ""))
            except KeyError as exc:
                raise AutomationError("NOT_FOUND", str(exc)) from exc
        if method == "mcp.session.list":
            return {"sessions": self.sessions_store.list()}

        session_id = params.get("sessionId")
        if method == "mcp.profiles.list":
            return [
                {"id": p.id, "name": p.name, "tags": p.tags, "running": self.sessions.is_running(p.id)}
                for p in self.store.list()
                if self.permissions.enabled(p.id)
            ]
        if method == "mcp.profiles.create":
            if not policy.get("allowProfileCreation"):
                raise AutomationError("PROFILE_CREATION_DISABLED", "先在 MCP 设置里允许 AI 创建环境")
            inp = params.get("input") or {}
            from .models import Profile
            from .randomize import random_fingerprint
            from .models import Fingerprint
            prof = Profile(name=str(inp.get("name") or "MCP 环境"),
                           notes=str(inp.get("notes") or ""),
                           fingerprint=random_fingerprint(seed=None))
            if isinstance(inp.get("fingerprint"), dict):
                prof.fingerprint = Fingerprint.from_dict(inp["fingerprint"])
            self.store.save(prof)
            self.permissions.set_profile(prof.id, True)
            return {"id": prof.id, "name": prof.name, "running": False}
        if method == "mcp.profiles.createBatch":
            if not policy.get("allowProfileCreation"):
                raise AutomationError("PROFILE_CREATION_DISABLED", "先在 MCP 设置里允许 AI 创建环境")
            created = []
            for item in (params.get("input") or [])[:200]:
                created.append(self.call("mcp.profiles.create", {"input": item if isinstance(item, dict) else {}}))
            return {"profiles": created, "count": len(created)}
        if method in ("mcp.scheduler.list", "mcp.tasks.list"):
            return self.scheduler.list()
        if method in ("mcp.scheduler.create", "mcp.tasks.create"):
            return self.scheduler.create(params.get("draft") or {})
        if method in ("mcp.scheduler.remove", "mcp.tasks.close"):
            tid = params.get("taskId")
            self.scheduler.remove(tid)
            return {"ok": True, "taskId": tid}

        profile_id = params.get("profileId")
        if not isinstance(profile_id, str) or not profile_id:
            raise AutomationError("INVALID_PARAMS", "环境 ID 无效")
        prof = self.store.get(profile_id)
        if not prof:
            raise AutomationError("NOT_FOUND", "环境不存在")
        if not self.permissions.enabled(profile_id):
            raise AutomationError("NOT_ALLOWED", "该环境未授权 MCP 控制")

        if method == "mcp.profiles.status":
            return {"id": prof.id, "name": prof.name, "running": self.sessions.is_running(prof.id)}
        if method == "mcp.profiles.launch":
            self.sessions.launch(profile_id)
            return {"id": prof.id, "name": prof.name, "running": True}
        if method == "mcp.profiles.close":
            self.sessions.close(profile_id)
            return {"id": prof.id, "name": prof.name, "running": False}

        c = self._controller(profile_id)
        try:
            if method == "mcp.pages.open":
                res = c.open(params.get("url", ""))
            elif method == "mcp.pages.read":
                res = c.snapshot(cursor=params.get("cursor"), page_size=params.get("pageSize") or 200,
                                 compact=bool(params.get("compact")))
            elif method == "mcp.pages.text":
                ref = params.get("ref")
                res = c.text_of(ref) if ref else c.markdown(params.get("maxChars") or 8000)
            elif method == "mcp.pages.attribute":
                res = c.attribute(params.get("ref"), params.get("name"))
            elif method == "mcp.pages.markdown":
                res = c.markdown(params.get("maxChars") or 8000)
            elif method == "mcp.pages.table":
                res = c.table(params.get("ref"), params.get("index") or 0,
                              params.get("maxRows") or 100, params.get("maxColumns") or 20)
            elif method == "mcp.pages.list":
                snap = c.snapshot(page_size=400)
                res = {"nodes": snap.get("nodes", [])}
            elif method == "mcp.pages.find":
                res = c.find(params.get("query", ""), params.get("maxResults") or 50)
            elif method == "mcp.pages.schema":
                res = c.page_schema()
            elif method == "mcp.pages.navigate":
                res = c.navigate(params.get("url", ""))
            elif method == "mcp.pages.reload":
                res = c.reload(bool(params.get("ignoreCache")))
            elif method == "mcp.pages.hover":
                res = c.hover(params.get("ref"))
            elif method == "mcp.pages.click":
                res = c.click(params.get("ref"))
            elif method == "mcp.pages.type":
                res = c.type_text(params.get("ref"), params.get("text"), params.get("clear", True) is not False)
            elif method == "mcp.pages.setChecked":
                res = c.set_checked(params.get("ref"), bool(params.get("checked")))
            elif method == "mcp.pages.selectOption":
                res = c.select_options(params.get("ref"), params.get("values") or [])
            elif method == "mcp.pages.screenshot":
                res = c.screenshot(False)
            elif method == "mcp.pages.fullScreenshot":
                res = c.screenshot(True)
            elif method == "mcp.pages.waitElement":
                res = c.wait_element(params.get("query", ""), params.get("timeoutMs") or 5000)
            elif method == "mcp.pages.waitText":
                res = c.wait_text(params.get("text", ""), params.get("timeoutMs") or 5000)
            elif method == "mcp.pages.waitUrl":
                res = c.wait_url(params.get("contains"), params.get("equals"), params.get("timeoutMs") or 5000)
            elif method == "mcp.pages.waitStable":
                res = c.wait_stable(params.get("timeoutMs") or 8000,
                                    params.get("networkIdleMs") or 500,
                                    params.get("domQuietMs") or 300)
            elif method == "mcp.pages.wait":
                res = c.wait_stable(params.get("timeoutMs") or 8000)
            elif method == "mcp.pages.back":
                res = c.back()
            elif method == "mcp.pages.forward":
                res = c.forward()
            elif method == "mcp.pages.scrollIntoView":
                res = c.scroll_into_view(params.get("ref"))
            elif method == "mcp.pages.scroll":
                res = c.scroll(params.get("x") or 0, params.get("y") or 0)
            elif method == "mcp.pages.rect":
                res = c.rect(params.get("ref"))
            elif method == "mcp.pages.clickPoint":
                res = c.click_point(params.get("x") or 0, params.get("y") or 0)
            elif method == "mcp.pages.clickAndHold":
                res = c.click_and_hold(params.get("ref"), params.get("durationMs") or 300)
            elif method == "mcp.pages.drag":
                res = c.drag(params.get("x1") or 0, params.get("y1") or 0,
                             params.get("x2") or 0, params.get("y2") or 0,
                             params.get("durationMs") or 200)
            elif method == "mcp.pages.key":
                res = c.press_key(params.get("key") or params.get("shortcut") or "")
            elif method == "mcp.pages.keys":
                res = c.press_keys(params.get("shortcut") or "", params.get("durationMs") or 0)
            elif method == "mcp.pages.dialog":
                res = c.handle_dialog(bool(params.get("accept")), params.get("promptText"))
            elif method == "mcp.pages.setInputFiles":
                res = c.set_input_files(params.get("ref"), params.get("paths") or [])
            elif method == "mcp.pages.targets":
                res = c.targets()
            elif method == "mcp.pages.waitDownload":
                res = c.wait_download(params.get("filenameContains"), params.get("timeoutMs") or 10000)
            elif method == "mcp.pages.select":
                ref = params.get("ref")
                vals = params.get("values")
                if vals is None and params.get("value") is not None:
                    vals = [params.get("value")]
                res = c.select_options(ref, list(vals or []))
            elif method == "mcp.pages.clickAndWait":
                res = c.click(params.get("ref"))
                if params.get("titleContains") or params.get("urlContains"):
                    deadline = time.time() + (params.get("timeoutMs") or 5000) / 1000.0
                    while time.time() < deadline:
                        title = c._safe("document.title") or ""
                        url = c._safe("location.href") or ""
                        if ((params.get("titleContains") and params["titleContains"] in title)
                                or (params.get("urlContains") and params["urlContains"] in url)):
                            res = dict(res, matched=True, title=title, url=url)
                            break
                        time.sleep(0.15)
            elif method == "mcp.network.list":
                res = c.network_list(params.get("limit") or 100)
            elif method == "mcp.network.offline":
                res = c.set_offline(bool(params.get("offline")))
            elif method == "mcp.network.get":
                res = c.network_get(params.get("id"), bool(params.get("includeBody")))
            elif method == "mcp.network.harStart":
                res = c.har_start()
            elif method == "mcp.network.harStop":
                res = c.har_stop()
            else:
                raise AutomationError("METHOD_NOT_ALLOWED", "MCP 方法不在白名单中")
            if session_id:
                self.sessions_store.record_task(str(session_id), method, profile_id, True)
            return res
        except PageError as exc:
            if session_id:
                self.sessions_store.record_task(str(session_id), method, profile_id, False, str(exc))
            raise AutomationError("PAGE_ERROR", str(exc)) from exc

    # ---------- JSON-RPC ----------
    def handle(self, req: dict[str, Any]) -> dict[str, Any]:
        rid = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        def ok(result: Any) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": rid, "result": result}

        def err(code: int, message: str) -> dict[str, Any]:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}

        if method == "initialize":
            self.initialized = True
            return ok({
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ownbrowser", "version": __version__},
            })
        if method == "notifications/initialized":
            return {"jsonrpc": "2.0", "id": None, "result": {}} if False else {"__notification__": True}
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": TOOLS})
        if method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            try:
                result = self._dispatch_tool(name, args)
                return ok({
                    "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                    "isError": False,
                })
            except Exception as exc:  # noqa: BLE001
                return ok({
                    "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                    "isError": True,
                })
        return err(-32601, f"Method not found: {method}")

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> Any:
        mapping = {
            "ob_profiles_list": ("mcp.profiles.list", lambda a: {}),
            "ob_profile_launch": ("mcp.profiles.launch", lambda a: {"profileId": a.get("profileId")}),
            "ob_profile_close": ("mcp.profiles.close", lambda a: {"profileId": a.get("profileId")}),
            "ob_pages_snapshot": ("mcp.pages.read", lambda a: {"profileId": a.get("profileId")}),
            "ob_pages_navigate": ("mcp.pages.navigate", lambda a: {"profileId": a.get("profileId"), "url": a.get("url")}),
            "ob_pages_click": ("mcp.pages.click", lambda a: {"profileId": a.get("profileId"), "ref": a.get("ref")}),
            "ob_pages_type": ("mcp.pages.type", lambda a: {"profileId": a.get("profileId"), "ref": a.get("ref"), "text": a.get("text")}),
            "ob_pages_read_text": ("mcp.pages.text", lambda a: a),
            "ob_pages_screenshot": ("mcp.pages.fullScreenshot" if args.get("fullPage") else "mcp.pages.screenshot",
                                    lambda a: {"profileId": a.get("profileId")}),
            "ob_pages_markdown": ("mcp.pages.markdown", lambda a: a),
            "ob_pages_find": ("mcp.pages.find", lambda a: a),
            "ob_pages_wait": ("mcp.pages.waitStable", lambda a: a),
            "ob_profile_status": ("mcp.profiles.status", lambda a: {"profileId": a.get("profileId")}),
            "ob_pages_hover": ("mcp.pages.hover", lambda a: {"profileId": a.get("profileId"), "ref": a.get("ref")}),
            "ob_pages_select": ("mcp.pages.selectOption", lambda a: a),
            "ob_network_list": ("mcp.network.list", lambda a: a),
            "ob_network_get": ("mcp.network.get", lambda a: {"profileId": a.get("profileId"), "id": a.get("id"), "includeBody": a.get("includeBody")}),
            "ob_network_har_start": ("mcp.network.harStart", lambda a: {"profileId": a.get("profileId")}),
            "ob_network_har_stop": ("mcp.network.harStop", lambda a: {"profileId": a.get("profileId")}),
            "ob_pages_back": ("mcp.pages.back", lambda a: {"profileId": a.get("profileId")}),
            "ob_pages_forward": ("mcp.pages.forward", lambda a: {"profileId": a.get("profileId")}),
            "ob_pages_scroll": ("mcp.pages.scroll", lambda a: {"profileId": a.get("profileId"), "x": a.get("x"), "y": a.get("y")}),
            "ob_pages_scroll_into_view": ("mcp.pages.scrollIntoView", lambda a: {"profileId": a.get("profileId"), "ref": a.get("ref")}),
            "ob_pages_rect": ("mcp.pages.rect", lambda a: {"profileId": a.get("profileId"), "ref": a.get("ref")}),
            "ob_pages_click_point": ("mcp.pages.clickPoint", lambda a: {"profileId": a.get("profileId"), "x": a.get("x"), "y": a.get("y")}),
            "ob_pages_drag": ("mcp.pages.drag", lambda a: a),
            "ob_pages_keys": ("mcp.pages.keys", lambda a: {"profileId": a.get("profileId"), "shortcut": a.get("shortcut")}),
            "ob_pages_key": ("mcp.pages.key", lambda a: {"profileId": a.get("profileId"), "key": a.get("key")}),
            "ob_pages_dialog": ("mcp.pages.dialog", lambda a: {"profileId": a.get("profileId"), "accept": bool(a.get("accept")), "promptText": a.get("promptText")}),
            "ob_pages_targets": ("mcp.pages.targets", lambda a: {"profileId": a.get("profileId")}),
            "ob_scheduler_list": ("mcp.scheduler.list", lambda a: {}),
            "ob_scheduler_create": ("mcp.scheduler.create", lambda a: {"draft": a.get("draft")}),
            "ob_session_start": ("mcp.session.start", lambda a: {"name": a.get("name"), "profileIds": a.get("profileIds")}),
            "ob_session_stop": ("mcp.session.stop", lambda a: {"sessionId": a.get("sessionId")}),
            "ob_session_list": ("mcp.session.list", lambda a: {}),
        }
        if name not in mapping:
            raise ValueError(f"unknown tool: {name}")
        method, build = mapping[name]
        return self.call(method, build(args))


def _write(obj: Any) -> None:
    line = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def serve_stdio(store, sessions, scheduler, vault) -> int:
    """读 stdin 的逐行 JSON，写到 stdout。"""
    server = McpServer(store, sessions, scheduler, vault)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        try:
            resp = server.handle(req if isinstance(req, dict) else {})
        except Exception as exc:  # noqa: BLE001
            resp = {"jsonrpc": "2.0", "id": req.get("id") if isinstance(req, dict) else None,
                    "error": {"code": -32603, "message": str(exc)}}
        if isinstance(resp, dict) and resp.get("__notification__"):
            continue  # 通知不需要回复
        _write(resp)
    return 0
