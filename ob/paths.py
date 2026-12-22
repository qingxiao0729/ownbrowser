"""测试与运行时目录：统一落在项目盘符下，兼容源码运行与 PyInstaller 冻结版。

原因：fingerprint-chromium 内核在部分 C 盘目录下创建 ProcessSingleton 锁文件会
失败（ERROR_ACCESS_DENIED），导致启动即退出（exit 21）。实测把 user-data-dir
放在 D 盘可正常工作。所以默认数据目录和测试临时目录都放在应用目录下。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path


def app_root() -> Path:
    """应用根目录（data/ 与 kernels/ 默认位置）。"""
    env = os.environ.get("OB_APP_DIR")
    if env:
        return Path(env).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_root() -> Path:
    """打包静态资源根目录（PyInstaller _MEIPASS 或应用根目录）。"""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
    return app_root()


def kernels_root() -> Path:
    """fingerprint-chromium 内核目录。"""
    env = os.environ.get("OB_KERNELS_DIR")
    if env:
        return Path(env).expanduser().resolve()
    primary = app_root() / "kernels"
    if primary.is_dir():
        return primary
    if getattr(sys, "frozen", False):
        # dist/OwnBrowser/OwnBrowser.exe 场景下允许回退到仓库根 kernels/
        fallback = app_root().parent.parent / "kernels"
        if fallback.is_dir():
            return fallback
    return primary


def project_root() -> Path:
    return app_root()


def data_root() -> Path:
    """运行时数据根目录（profiles / scheduler / mcp / logs 都在下面）。"""
    env = os.environ.get("OB_PROFILES_DIR")
    if env:
        return Path(env).expanduser().resolve().parent
    return (app_root() / "data").resolve()


def temp_root() -> Path:
    root = data_root() / "tmp"
    root.mkdir(parents=True, exist_ok=True)
    return root


def make_temp_dir(prefix: str = "ob-") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(temp_root())))


class TempDir:
    """with 语句版：跑完自动删。"""

    def __init__(self, prefix: str = "ob-"):
        self.prefix = prefix
        self.path: Path | None = None

    def __enter__(self) -> Path:
        self.path = make_temp_dir(self.prefix)
        return self.path

    def __exit__(self, *exc) -> None:
        if self.path:
            shutil.rmtree(self.path, ignore_errors=True)
