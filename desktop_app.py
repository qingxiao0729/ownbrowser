"""OwnBrowser WebView2 桌面版打包入口。"""

from __future__ import annotations

import argparse
import os
import sys
import traceback
from pathlib import Path


def _log_crash(tb: str) -> None:
    err_path = os.environ.get("OB_SMOKE_ERR")
    if not err_path:
        base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
        err_path = str(base / "data" / "logs" / "desktop-crash.log")
    try:
        p = Path(err_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(tb, encoding="utf-8")
    except Exception:
        pass
    if sys.stderr is not None:
        try:
            sys.stderr.write(tb)
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    try:
        from ob.desktop import run_desktop

        parser = argparse.ArgumentParser(description="OwnBrowser 桌面版")
        parser.add_argument("--host", default="127.0.0.1")
        parser.add_argument("--port", type=int, default=0, help="0 = 自动分配空闲端口")
        parser.add_argument("--chrome", default=None)
        parser.add_argument("--smoke", action="store_true", help="启动自检后立即退出")
        args = parser.parse_args(argv)
        return run_desktop(host=args.host, port=args.port, chrome=args.chrome, smoke=args.smoke)
    except Exception:
        _log_crash(traceback.format_exc())
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
