"""把一次真实运行的终端输出逐字渲染成 PNG（`docs/screenshots/` 用）。

**这不是设计稿**：脚本先真实执行命令、捕获 stdout，再把捕获到的文本原样
排版成图。图里每一个字都来自真实运行，不做任何修饰或补写。原始文本同时
另存为 `.txt`，便于逐字核对。

    python scripts/capture_terminal_shot.py
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

PROJECT_DIR = pathlib.Path(__file__).resolve().parents[1]
SHOTS = PROJECT_DIR / "docs" / "screenshots"

#: 与设计令牌同源的终端配色（深色终端，模拟护理部办公机的命令行窗口）。
BACKGROUND = (30, 34, 41)
FOREGROUND = (214, 220, 229)
PROMPT = (126, 189, 255)
DIM = (138, 147, 161)
TITLE = (24, 28, 34)


def _font(size: int) -> ImageFont.FreeTypeFont:
    """找一款能显示中文的等宽字体；找不到就退回默认位图字体。"""

    candidates = [
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/msyh.ttc",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:  # pragma: no cover - 字体不可读时换下一款
                continue
    return ImageFont.load_default()


def render(lines: list[tuple[str, str]], out_path: pathlib.Path, title: str) -> None:
    """把 (样式, 文本) 列表渲染成一张终端截图。"""

    font = _font(15)
    title_font = _font(13)
    line_height = 24
    margin = 22
    title_height = 34

    width = 960
    height = title_height + margin * 2 + line_height * len(lines)
    image = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(image)

    # 标题条（三色窗口按钮）
    draw.rectangle([0, 0, width, title_height], fill=TITLE)
    for index, color in enumerate([(255, 95, 86), (255, 189, 46), (39, 201, 63)]):
        cx = 18 + index * 20
        draw.ellipse([cx - 6, title_height // 2 - 6, cx + 6, title_height // 2 + 6], fill=color)
    draw.text((90, 9), title, font=title_font, fill=DIM)

    y = title_height + margin
    for style, text in lines:
        color = {"cmd": PROMPT, "out": FOREGROUND, "dim": DIM}.get(style, FOREGROUND)
        draw.text((margin, y), text, font=font, fill=color)
        y += line_height

    out_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(out_path)


def capture(command: list[str], stem: str, title: str) -> int:
    """真实跑一条命令，把 stdout 逐字渲染成一张终端截图。"""

    env = dict(os.environ)
    env["PYTHONPATH"] = str(PROJECT_DIR / "src")
    completed = subprocess.run(
        command,
        cwd=PROJECT_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,  # 两股输出合并，保留真实先后顺序
        text=True,
    )

    lines: list[tuple[str, str]] = [("cmd", "$ " + " ".join(command[1:]))]
    for raw in completed.stdout.splitlines():
        style = "dim" if raw.startswith(("  ", "坏行", "整批")) else "out"
        lines.append((style, raw))
    lines.append(("cmd", "$ "))
    lines.append(("dim", f"# 退出码 {completed.returncode}"))

    SHOTS.mkdir(parents=True, exist_ok=True)
    (SHOTS / f"{stem}.txt").write_text(completed.stdout, encoding="utf-8")
    render(lines, SHOTS / f"{stem}.png", title)
    print(f"已写出 {SHOTS / f'{stem}.png'}")
    return completed.returncode


def main() -> int:
    index_command = [
        sys.executable,
        "-m",
        "nursing_incident_pattern",
        "index",
        "--inbox",
        "tests/samples",
        "--out",
        "out/patterns.csv",
    ]
    theme_command = [
        sys.executable,
        "-m",
        "nursing_incident_pattern",
        "theme",
        "--check",
    ]

    index_code = capture(index_command, "01-cli-index", "护理不良事件模式分析系统 · 建立本批次索引")
    theme_code = capture(theme_command, "02-cli-theme-check", "护理不良事件模式分析系统 · 设计令牌与主题体检")
    return index_code or theme_code


if __name__ == "__main__":
    raise SystemExit(main())
