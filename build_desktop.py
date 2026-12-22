"""生成应用图标并调用 PyInstaller 打包 OwnBrowser WebView2 桌面版（onedir）。"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
ICON_PATH = STATIC / "icon.ico"


def generate_icon(out_path: Path) -> None:
    """用 Pillow 绘制简洁的深蓝盾牌浏览器图标（多尺寸 .ico）。"""
    from PIL import Image, ImageDraw

    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 圆角蓝色渐变风底座
    draw.rounded_rectangle([12, 12, 244, 244], radius=56, fill=(79, 140, 255, 255))
    draw.rounded_rectangle([12, 12, 244, 244], radius=56, outline=(157, 192, 255, 255), width=6)

    # 盾牌轮廓
    shield = [
        (128, 48),
        (194, 76),
        (190, 142),
        (128, 206),
        (66, 142),
        (62, 76),
    ]
    draw.polygon(shield, fill=(17, 25, 42, 255), outline=(237, 241, 247, 255))
    draw.line(shield + [shield[0]], fill=(237, 241, 247, 255), width=10, joint="curve")

    # 中心指纹圆环点
    draw.ellipse([98, 98, 158, 158], outline=(79, 140, 255, 255), width=10)
    draw.ellipse([117, 117, 139, 139], fill=(237, 241, 247, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    print(f"图标已生成: {out_path}")


def link_kernels(dist_app: Path) -> None:
    """在 <dist_app>/kernels 创建 NTFS 目录联接指向仓库 kernels/（零拷贝）。"""
    src = ROOT / "kernels"
    dst = dist_app / "kernels"
    if not src.is_dir():
        print("未找到源 kernels 目录，跳过联接")
        return
    if dst.exists():
        print(f"kernels 目录/联接已存在: {dst}")
        return
    if os.name == "nt":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)], capture_output=True, text=True)
        print(r.stdout.strip() or r.stderr.strip())
        if r.returncode != 0:
            raise RuntimeError(f"创建 kernels 联接失败: {r.stderr}")
    else:
        dst.symlink_to(src, target_is_directory=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="打包 OwnBrowser WebView2 桌面版")
    parser.add_argument("--out", default=str(ROOT / "dist"), help="输出父目录（默认 dist/；Windows 下建议避开 Low-IL 目录，如 D:\\）")
    args = parser.parse_args()
    dist_root = Path(args.out).resolve()
    dist_app = dist_root / "OwnBrowser"

    generate_icon(ICON_PATH)
    add_data = f"{STATIC}{os.pathsep}static"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onedir",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--name", "OwnBrowser",
        "--distpath", str(dist_root),
        "--icon", str(ICON_PATH),
        "--add-data", add_data,
        "--exclude-module", "PyQt5",
        "--exclude-module", "PyQt6",
        "--exclude-module", "PySide2",
        "--exclude-module", "PySide6",
        "--exclude-module", "qtpy",
        "--exclude-module", "tkinter",
        "--collect-all", "webview",
        "--collect-all", "pythonnet",
        "--collect-all", "clr_loader",
        "--collect-all", "pystray",
        "--hidden-import", "bottle",
        "--hidden-import", "proxy_tools",
        "--hidden-import", "websocket",
        "--hidden-import", "ob.windowsync",
        "--hidden-import", "ob.kernels_manager",
        "--hidden-import", "ob.diagnostics",
        "--hidden-import", "ob.hardware_profiles",
        "--hidden-import", "ob.desktop",
        str(ROOT / "desktop_app.py"),
    ]
    print("执行:", " ".join(cmd), flush=True)
    r = subprocess.run(cmd, cwd=str(ROOT))
    if r.returncode != 0:
        return r.returncode
    link_kernels(dist_app)
    exe = dist_app / "OwnBrowser.exe"
    print(f"打包完成: {exe} (exists={exe.is_file()})")
    return 0 if exe.is_file() else 1


if __name__ == "__main__":
    raise SystemExit(main())
