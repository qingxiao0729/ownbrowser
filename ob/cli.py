"""OwnBrowser 命令行入口。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from . import cloud
from .auth import AuthManager
from .launcher import find_chrome
from .models import Profile
from .randomize import random_fingerprint
from .server import create_server
from .session import SessionManager
from .store import ProfileStore


def _out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_init(args) -> int:
    store = ProfileStore()
    if not store.list():
        from .server import SEED_PROFILES
        from .models import Fingerprint, ScreenSpec, WindowSpec, WebGLSpec
        for name, notes, tz, locale, ua_plat, ua_ver, platform, ua, screen, window, hc, dm in SEED_PROFILES:
            fp = Fingerprint(
                user_agent=ua, ua_platform=ua_plat, ua_platform_version=ua_ver, platform=platform,
                timezone=tz, locale=locale, language=locale,
                screen=screen, window=window,
                hardware_concurrency=hc, device_memory=dm,
                webgl=WebGLSpec(vendor="Google Inc. (NVIDIA)",
                                renderer="ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11)"),
            )
            store.save(Profile(name=name, notes=notes, fingerprint=fp))
    profs = store.list()
    _out({"ok": True, "profiles_dir": str(store.root), "count": len(profs),
          "profiles": [{"id": p.id, "name": p.name} for p in profs]})
    return 0


def cmd_list(args) -> int:
    store = ProfileStore()
    sm = SessionManager(store, chrome_exe=args.chrome)
    profs = store.list()
    if args.json:
        _out([dict(p.to_dict(), running=sm.is_running(p.id)) for p in profs])
    else:
        for p in profs:
            flag = "● 运行中" if sm.is_running(p.id) else "○ 未运行"
            print(f"{p.id}  {p.name:<16} {flag}  {p.fingerprint.timezone}  {p.fingerprint.user_agent[:60]}")
    return 0


def cmd_new(args) -> int:
    store = ProfileStore()
    fp = Profile().fingerprint if args.copy == "default" else random_fingerprint(seed=args.seed)
    if args.copy and args.copy not in ("default", "random"):
        src = store.get(args.copy)
        if not src:
            print(f"源 profile 不存在: {args.copy}", file=sys.stderr)
            return 2
        fp = src.fingerprint.clone()
    prof = store.save(Profile(name=args.name, fingerprint=fp))
    _out({"ok": True, "profile": prof.to_dict()})
    return 0


def cmd_launch(args) -> int:
    store = ProfileStore()
    sm = SessionManager(store, chrome_exe=args.chrome)
    try:
        status = sm.launch(args.id, url=args.url, connect=not args.no_cdp, headless=args.headless)
    except Exception as exc:
        print(f"启动失败: {exc}", file=sys.stderr)
        return 1
    _out({"ok": True, "status": status})
    if args.probe:
        try:
            _out({"probe": sm.probe(args.id)})
        except Exception as exc:
            print(f"probe 失败: {exc}", file=sys.stderr)
    if args.keep:
        print("浏览器已启动，Ctrl+C 结束", file=sys.stderr)
        try:
            while sm.is_running(args.id):
                import time
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    else:
        sm.close(args.id)
    return 0


def cmd_probe(args) -> int:
    store = ProfileStore()
    sm = SessionManager(store, chrome_exe=args.chrome)
    try:
        sm.launch(args.id, url=args.url, connect=True, headless=args.headless)
        probe = sm.probe(args.id)
    except Exception as exc:
        print(f"探测失败: {exc}", file=sys.stderr)
        return 1
    finally:
        sm.close(args.id)
    _out({"probe": probe})
    fp = store.get(args.id).fingerprint
    checks = {
        "userAgent": probe.get("userAgent") == fp.user_agent,
        "platform": probe.get("platform") == fp.platform,
        "language": probe.get("language") == fp.language,
        "timezone": probe.get("timezone") == fp.timezone,
        "webdriver": probe.get("webdriver") is None or probe.get("webdriver") is False,
        "screen": probe.get("screen", {}).get("width") == fp.screen.width
        and probe.get("screen", {}).get("height") == fp.screen.height,
        "hardwareConcurrency": probe.get("hardwareConcurrency") == fp.hardware_concurrency,
        "deviceMemory": probe.get("deviceMemory") == fp.device_memory,
        "webgl": (probe.get("webgl") or {}).get("renderer") == fp.webgl.renderer,
    }
    _out({"checks": checks})
    return 0 if all(checks.values()) else 3


def cmd_serve(args) -> int:
    if args.headless:
        os.environ["OB_HEADLESS"] = args.headless
    store = ProfileStore()
    sm = SessionManager(store, chrome_exe=args.chrome)
    auth = AuthManager.from_env_and_args(
        host=args.host,
        token=args.auth_token,
        username=args.auth_user,
        password=args.auth_password,
        allow_insecure_no_auth=args.allow_insecure_no_auth,
    )
    srv = create_server(store, sm, host=args.host, port=args.port, auth=auth)
    host, port = srv.server_address[:2]
    ds = cloud.display_status()
    print(f"OwnBrowser 控制台: http://{host}:{port}", flush=True)
    print(f"显示模式: {ds['effectiveDefaultMode']} ({ds['reason']})", flush=True)
    if auth.enabled:
        modes = []
        if auth.config.token:
            modes.append("Token")
        if auth.config.password:
            modes.append(f"Password({auth.config.username})")
        print(f"访问鉴权: 已启用 ({' / '.join(modes)})", flush=True)
        if auth.config.auto_generated:
            print(f"[安全提示] 检测到非回环监听，已自动生成一次性访问令牌: {auth.config.token}", flush=True)
            print("           生产环境请显式设置 OB_AUTH_TOKEN 或 OB_AUTH_PASSWORD。", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        srv.server_close()
        sm.close_all()
    return 0


def cmd_selftest(args) -> int:
    from .selftest import run_all
    return run_all(chrome_exe=args.chrome, skip_browser=args.skip_browser, verbose=not args.quiet)


def cmd_desktop(args) -> int:
    from .desktop import run_desktop
    return run_desktop(host=args.host, port=args.port, chrome=args.chrome, smoke=args.smoke)


def cmd_mcp(args) -> int:
    """以 stdio 方式跑 MCP 服务（供 AI 客户端拉起）。"""
    from .mcp import serve_stdio
    from .scheduler import AuditLog, SchedulerManager, TaskStore
    store = ProfileStore()
    sm = SessionManager(store, chrome_exe=args.chrome)
    vault = store.vault
    scheduler = SchedulerManager(TaskStore(vault), sm, AuditLog(vault))
    try:
        scheduler.store.initialize()
    except Exception:
        pass
    return serve_stdio(store, sm, scheduler, vault)


def cmd_schedule(args) -> int:
    from .scheduler import AuditLog, SchedulerManager, TaskStore
    store = ProfileStore()
    sm = SessionManager(store, chrome_exe=args.chrome)
    vault = store.vault
    mgr = SchedulerManager(TaskStore(vault), sm, AuditLog(vault))
    mgr.store.initialize()
    mgr.audit.initialize() if mgr.audit else None
    if args.action == "list":
        _out({"tasks": mgr.list()})
    elif args.action == "add":
        draft = {
            "name": args.name,
            "profileId": args.profile,
            "action": args.task,
            "schedule": {"kind": args.kind, "runAt": args.run_at, "time": args.time,
                         "weekdays": [int(x) for x in (args.weekdays or "").split(",") if x.strip()]},
            "enabled": True,
            "missedPolicy": args.missed,
            "maxRetries": args.retries,
            "retryDelayMinutes": args.retry_delay,
        }
        if args.kind != "once":
            draft["schedule"].pop("runAt", None)
        if args.kind != "weekly":
            draft["schedule"].pop("weekdays", None)
        task = mgr.create(draft)
        _out({"ok": True, "task": task})
    elif args.action == "run":
        mgr.run_now(args.id)
        _out({"ok": True})
    elif args.action == "remove":
        mgr.remove(args.id)
        _out({"ok": True})
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ownbrowser", description="OwnBrowser —— 你自己的指纹浏览器")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="初始化默认 profile")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("list", help="列出 profile")
    s.add_argument("--chrome", default=None)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_list)

    s = sub.add_parser("new", help="新建 profile")
    s.add_argument("name")
    s.add_argument("--copy", default=None, help="复制某个已有 profile 的指纹（id）")
    s.add_argument("--seed", type=int, default=None)
    s.set_defaults(func=cmd_new)

    s = sub.add_parser("launch", help="启动 profile")
    s.add_argument("id")
    s.add_argument("--url", default=None)
    s.add_argument("--chrome", default=None)
    s.add_argument("--headless", choices=["auto", "new", "off"], default=None, help="显示模式")
    s.add_argument("--no-cdp", action="store_true")
    s.add_argument("--probe", action="store_true")
    s.add_argument("--keep", action="store_true")
    s.set_defaults(func=cmd_launch)

    s = sub.add_parser("probe", help="启动并探测指纹是否生效")
    s.add_argument("id")
    s.add_argument("--url", default=None)
    s.add_argument("--chrome", default=None)
    s.add_argument("--headless", choices=["auto", "new", "off"], default=None, help="显示模式")
    s.set_defaults(func=cmd_probe)

    s = sub.add_parser("serve", help="启动 Web 控制台")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--chrome", default=None)
    s.add_argument("--auth-token", default=None, help="API / 控制台访问令牌（也可设 OB_AUTH_TOKEN）")
    s.add_argument("--auth-user", default=None, help="登录用户名（默认 admin，也可设 OB_AUTH_USER）")
    s.add_argument("--auth-password", default=None, help="登录密码（也可设 OB_AUTH_PASSWORD）")
    s.add_argument("--allow-insecure-no-auth", action="store_true", help="允许非回环地址无鉴权监听（不推荐）")
    s.add_argument("--headless", choices=["auto", "new", "off"], default=None, help="默认显示模式")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("desktop", help="启动 WebView2 桌面版控制台")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=0, help="0 = 自动分配空闲端口")
    s.add_argument("--chrome", default=None)
    s.add_argument("--smoke", action="store_true", help="启动自检后退出")
    s.set_defaults(func=cmd_desktop)

    s = sub.add_parser("selftest", help="自检（含真实浏览器）")
    s.add_argument("--chrome", default=None)
    s.add_argument("--skip-browser", action="store_true")
    s.add_argument("--quiet", action="store_true")
    s.set_defaults(func=cmd_selftest)

    s = sub.add_parser("mcp", help="以 stdio 模式运行 MCP 服务（供 AI 客户端拉起）")
    s.add_argument("--chrome", default=None)
    s.set_defaults(func=cmd_mcp)

    s = sub.add_parser("schedule", help="计划任务（定时启动/关闭环境）")
    s.add_argument("--chrome", default=None)
    sub2 = s.add_subparsers(dest="action", required=True)
    a = sub2.add_parser("list", help="列出计划任务")
    a = sub2.add_parser("add", help="新增计划任务")
    a.add_argument("--name", required=True)
    a.add_argument("--profile", required=True)
    a.add_argument("--task", choices=["launch", "close"], default="launch")
    a.add_argument("--kind", choices=["once", "daily", "weekly"], default="daily")
    a.add_argument("--run-at", default=None, help="once 用：ISO 时间")
    a.add_argument("--time", default="09:00", help="daily/weekly 用：HH:MM")
    a.add_argument("--weekdays", default=None, help="weekly 用：0-6 逗号分隔（0=周日）")
    a.add_argument("--missed", choices=["run_once", "skip"], default="skip")
    a.add_argument("--retries", type=int, default=0)
    a.add_argument("--retry-delay", type=int, default=5)
    a = sub2.add_parser("run", help="立即执行一次")
    a.add_argument("id")
    a = sub2.add_parser("remove", help="删除计划任务")
    a.add_argument("id")
    s.set_defaults(func=cmd_schedule)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
