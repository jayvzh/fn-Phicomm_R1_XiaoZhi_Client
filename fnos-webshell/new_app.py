#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 fnOS Web 入口空壳 FPK 项目，可选调用 fpk.py 构建。

生成的应用不监听端口、不做反向代理，只用 iframe 打开：
    http://<fnOS访问主机>:<向导端口>/

用法示例:
  python webshell.py --appname r1shell --title "R1控制台" --port 8501 --build
  python webshell.py --appname ha --title "HomeAssistant" --port 8123 --preset green
  python webshell.py --appname xxx --title "我的应用" --icon myicon.png

默认输出到 ./fnos-webshell/：
  apps/<appname>/   可编辑的 FPK 项目
  dist/             --build 生成的 FPK

不同 --appname 的包可并存安装。应用名、标题和图标在构建时确定；
端口在安装/配置向导中填写，安装后可在应用设置中修改。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

PRESETS = {
    "blue": "#4F7CF0", "green": "#34A853", "orange": "#FF8C1A",
    "purple": "#8B5CF6", "red": "#E5484D", "teal": "#12A594",
    "cyan": "#06B6D4", "pink": "#EC4899",
}

PORT_RE = r"^([1-9][0-9]{0,3}|[1-5][0-9]{4}|6[0-4][0-9]{3}|65[0-4][0-9]{2}|655[0-2][0-9]|6553[0-5])$"
APPNAME_RE = r"^[A-Za-z][A-Za-z0-9]{2,31}$"


def write_text(path: Path, body: str) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(body)


def gen_icon(out_dir: Path, title: str, base_hex: str,
             custom_png: Optional[str]) -> None:
    try:
        from PIL import Image, ImageDraw, ImageFont, ImageOps
    except ImportError:
        sys.exit("生成图标需要 Pillow：python -m pip install pillow")

    out_dir.mkdir(parents=True, exist_ok=True)

    def render(size: int) -> "Image.Image":
        if custom_png:
            img = Image.open(custom_png).convert("RGBA")
            side = min(img.size)
            img = ImageOps.fit(img, (side, side), Image.LANCZOS)
            return img.resize((size, size), Image.LANCZOS)

        base = tuple(int(base_hex[i:i + 2], 16) for i in (1, 3, 5))

        def shade(c, factor):
            return tuple(max(0, min(255, int(v * factor))) for v in c)

        top, bot = shade(base, 1.22), shade(base, 0.82)
        img = Image.new("RGBA", (size, size))
        px = img.load()
        for y in range(size):
            t = y / max(1, size - 1)
            row = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)) + (255,)
            for x in range(size):
                px[x, y] = row

        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, size - 1, size - 1],
            radius=int(size * 0.22), fill=255)
        img.putalpha(mask)

        ch = (title or "W")[0].upper()
        win_fonts = [
            Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / name
            for name in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "arialbd.ttf")
        ]
        posix_fonts = [
            Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
            Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ]
        font = None
        for candidate in win_fonts + posix_fonts:
            if candidate.exists():
                try:
                    font = ImageFont.truetype(str(candidate), int(size * 0.52))
                    break
                except OSError:
                    continue

        if font is not None:
            draw = ImageDraw.Draw(img)
            left, top_, right, bottom = draw.textbbox((0, 0), ch, font=font)
            draw.text(
                ((size - (right - left)) / 2 - left,
                 (size - (bottom - top_)) / 2 - top_),
                ch, font=font, fill=(255, 255, 255, 255))
        return img

    render(64).save(out_dir / "icon_64.png")
    render(256).save(out_dir / "icon_256.png")


def build_manifest(a) -> str:
    lines = [
        f"appname={a.appname}",
        f"version={a.version}",
        f"display_name={a.title}",
        f"desc={a.desc}",
        "source=thirdparty",
        f"maintainer={a.maintainer}",
        "platform=all",
        "desktop_uidir=ui",
        f"desktop_applaunchname={a.appname}.main",
        "disable_authorization_path=true",
        "os_min_version=1.1.8",
        f"changelog={a.version} 初始版本",
    ]
    if a.maintainer_url:
        lines.insert(lines.index("platform=all"),
                     f"maintainer_url={a.maintainer_url}")
    return "\n".join(lines) + "\n"


def build_ui_config(a) -> str:
    cfg = {
        ".url": {
            f"{a.appname}.main": {
                "title": a.title,
                "icon": "images/icon_{0}.png",
                "type": "iframe",
                "protocol": a.protocol,
                "port": "${wizard_app_port}",
                "url": "/",
                "allUsers": True,
            }
        }
    }
    return json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"


def wizard_json(port: int) -> str:
    steps = [{
        "stepTitle": "服务设置",
        "items": [
            {
                "type": "tips",
                "helpText": "入口固定打开当前 fnOS 主机的指定端口。服务在本机时直接填其端口；服务在其他局域网设备时，请先在 Lucky 等反向代理中配置“本机端口 → 目标设备地址:端口”，再填写本机反代监听端口。",
            },
            {
                "type": "text",
                "field": "wizard_app_port",
                "label": "Web 服务端口",
                "initValue": str(port),
                "rules": [
                    {"required": True, "message": "请输入端口"},
                    {"pattern": PORT_RE, "message": "端口须为 1-65535 的数字"},
                ],
            },
        ],
    }]
    return json.dumps(steps, ensure_ascii=False, indent=2) + "\n"


CMD_MAIN = """#!/bin/bash
# 纯入口壳：用一个几乎不占资源的保活进程让应用中心显示“运行中”。
PID_FILE="${TRIM_PKGVAR}/app.pid"
LOG_FILE="${TRIM_PKGVAR}/app.log"

mkdir -p "${TRIM_PKGVAR}" 2>/dev/null || true

running() {
    [ -f "$PID_FILE" ] || return 1
    local pid
    pid="$(head -n 1 "$PID_FILE" | tr -d '[:space:]')"
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

case "$1" in
  start)
    if running; then exit 0; fi
    rm -f "$PID_FILE"
    nohup sleep infinity >>"$LOG_FILE" 2>&1 &
    echo $! > "$PID_FILE"
    exit 0 ;;
  stop)
    if [ -f "$PID_FILE" ]; then
      pid="$(head -n 1 "$PID_FILE" | tr -d '[:space:]')"
      if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        kill -TERM "$pid" 2>/dev/null || true
        i=0
        while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 10 ]; do sleep 1; i=$((i+1)); done
        kill -KILL "$pid" 2>/dev/null || true
      fi
      rm -f "$PID_FILE"
    fi
    exit 0 ;;
  status)
    if running; then exit 0; fi
    exit 3 ;;
  *)
    [ -n "${TRIM_TEMP_LOGFILE:-}" ] && echo "Unknown command: $1" > "$TRIM_TEMP_LOGFILE"
    exit 1 ;;
esac
"""

CMD_INSTALL_INIT = """#!/bin/bash
# 安装前只读校验端口（不创建任何目录）
if [ -n "${wizard_app_port:-}" ]; then
  case "$wizard_app_port" in
    ''|*[!0-9]*)
      echo "端口必须是数字: $wizard_app_port" > "${TRIM_TEMP_LOGFILE:-/dev/null}"
      exit 1 ;;
  esac
  if [ "$wizard_app_port" -lt 1 ] || [ "$wizard_app_port" -gt 65535 ]; then
    echo "端口范围应为 1-65535: $wizard_app_port" > "${TRIM_TEMP_LOGFILE:-/dev/null}"
    exit 1
  fi
fi
exit 0
"""

CMD_NOOP = """#!/bin/bash
# 无需处理
exit 0
"""


def write_pkg(a) -> Path:
    pkg = a.out_dir / "apps" / a.appname
    if pkg.exists():
        sys.exit(f"错误: 包目录已存在，换一个 --appname 或先删除 {pkg}")

    (pkg / "app/ui/images").mkdir(parents=True)
    (pkg / "cmd").mkdir()
    (pkg / "config").mkdir()
    (pkg / "wizard").mkdir()

    write_text(pkg / "manifest", build_manifest(a))
    write_text(pkg / "app/ui/config", build_ui_config(a))
    write_text(pkg / "wizard/install", wizard_json(a.port))
    write_text(pkg / "wizard/config", wizard_json(a.port))
    write_text(
        pkg / "config/privilege",
        json.dumps(
            {"defaults": {"run-as": "package"},
             "username": a.appname, "groupname": a.appname},
            ensure_ascii=False, indent=2) + "\n")
    write_text(pkg / "config/resource", "{}\n")

    scripts = {
        "main": CMD_MAIN,
        "install_init": CMD_INSTALL_INIT,
        "uninstall_init": CMD_NOOP,
    }
    for name in ("install_callback", "upgrade_init", "upgrade_callback",
                 "uninstall_callback", "config_init", "config_callback"):
        scripts[name] = CMD_NOOP
    for name, body in scripts.items():
        write_text(pkg / "cmd" / name, body)

    color = a.color or PRESETS.get(a.preset, PRESETS["blue"])
    gen_icon(pkg / "app/ui/images", a.title, color, a.icon)
    (pkg / "ICON.PNG").write_bytes(
        (pkg / "app/ui/images" / "icon_64.png").read_bytes())
    (pkg / "ICON_256.PNG").write_bytes(
        (pkg / "app/ui/images" / "icon_256.png").read_bytes())
    return pkg


def to_wsl_path(path: Path) -> str:
    value = str(path.resolve())
    if len(value) >= 2 and value[1] == ":":
        return "/mnt/" + value[0].lower() + value[2:].replace("\\", "/")
    raise SystemExit(f"无法自动转换为 WSL 路径: {value}")


def resolve_fpk_py(a) -> Path:
    candidates = []
    if a.fpk_tool:
        candidates.append(Path(a.fpk_tool))
    if os.environ.get("FPK_PY"):
        candidates.append(Path(os.environ["FPK_PY"]))
    candidates.extend([
        Path(__file__).resolve().parent / "fpk.py",
        Path.home() / ".trae-cn/skills/fn-fpk-builder-skill/scripts/fpk.py",
    ])
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise SystemExit(
        "找不到 fpk.py；请用 --fpk-tool /path/to/fpk.py 或设置 FPK_PY，"
        "也可以不加 --build，仅生成项目")


def run_build(a, pkg: Path) -> int:
    fpk_py = resolve_fpk_py(a)

    dist = (a.out_dir / "dist").resolve()
    dist.mkdir(parents=True, exist_ok=True)

    if os.name == "nt":
        if not shutil.which("wsl"):
            sys.exit("Windows 构建需要 WSL；也可以把项目复制到 Linux 后运行 fpk.py build")
        inner = [
            "python3", to_wsl_path(fpk_py),
        ]
        paths = {
            "toolchain": [],
            "doctor": ["--project", to_wsl_path(pkg)],
            "build": ["--project", to_wsl_path(pkg), "--out", to_wsl_path(dist)],
        }
        prefix = ["wsl"]
        if a.wsl_distro:
            prefix += ["-d", a.wsl_distro]
        prefix += ["--"]
        runner = lambda action: prefix + inner + [action] + paths[action]
    elif sys.platform.startswith("linux"):
        base = [sys.executable, str(fpk_py)]
        paths = {
            "toolchain": [],
            "doctor": ["--project", str(pkg.resolve())],
            "build": ["--project", str(pkg.resolve()), "--out", str(dist)],
        }
        runner = lambda action: base + [action] + paths[action]
    else:
        sys.exit("当前系统不能直接运行 fnpack；请在 Linux/WSL 中执行 fpk.py build")

    commands = [
        runner("toolchain") + ["--install"],
        runner("doctor"),
        runner("build"),
    ]
    for cmd in commands:
        print("+", " ".join(cmd), flush=True)
        result = subprocess.run(cmd)
        if result.returncode != 0:
            return result.returncode

    artifact = dist / f"{a.appname}-{a.version}-fnos-all.fpk"
    if artifact.exists():
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        print(f"\nFPK: {artifact}")
        print(f"SHA-256: {digest}")
    return 0


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--appname", required=True,
                        help="唯一包名，3-32 位、字母开头的字母数字组合")
    parser.add_argument("--title", help="显示名称，默认同 appname")
    parser.add_argument("--desc", default="Web 服务空壳入口。", help="应用描述")
    parser.add_argument("--port", type=int, default=8080,
                        help="向导默认端口，安装后可修改，默认 8080")
    parser.add_argument("--protocol", choices=("http", "https"), default="http",
                        help="入口协议，默认 http；必须与目标服务一致")
    parser.add_argument("--preset", choices=sorted(PRESETS), default="blue",
                        help="预设图标配色，默认 blue")
    parser.add_argument("--color", help="自定义图标基色，如 #4F7CF0，优先于 --preset")
    parser.add_argument("--icon", help="自定义 PNG 图标路径，自动裁剪缩放为 64/256")
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument("--maintainer", default="fnos-webshell")
    parser.add_argument("--maintainer-url", default="")
    parser.add_argument("--out-dir", type=Path, default=Path.cwd() / "fnos-webshell",
                        help="输出工作目录，默认 ./fnos-webshell")
    parser.add_argument("--wsl-distro", default="",
                        help="Windows 构建时指定 WSL 发行版；默认使用 WSL 默认发行版")
    parser.add_argument("--fpk-tool", default="",
                        help="fpk.py 路径；也可用环境变量 FPK_PY 指定")
    parser.add_argument("--build", action="store_true",
                        help="生成后调用 fpk.py 完成 toolchain/doctor/build")
    a = parser.parse_args()

    if not re.match(APPNAME_RE, a.appname):
        parser.error("appname 需为 3-32 位、字母开头的字母数字组合")
    if not 1 <= a.port <= 65535:
        parser.error("默认端口须为 1-65535")
    if a.color and not re.fullmatch(r"#[0-9a-fA-F]{6}", a.color):
        parser.error("--color 必须是 #RRGGBB 格式")
    if a.icon and not Path(a.icon).is_file():
        parser.error(f"图标文件不存在: {a.icon}")

    a.title = a.title or a.appname
    a.out_dir = a.out_dir.resolve()
    pkg = write_pkg(a)
    print(f"已生成包项目: {pkg}")

    if a.build:
        sys.exit(run_build(a, pkg))

    print("下一步：加 --build 自动打包，或手动运行 fpk.py doctor/build")


if __name__ == "__main__":
    main()
