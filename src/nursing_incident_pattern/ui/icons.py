"""Lucide SVG 图标资源：加载、渲染、按令牌着色。

图标随包分发在 `ui/assets/icons/`（28 枚，对应 `design-system/tokens.json`
的 `icon.set` 清单）。渲染走 `QSvgRenderer`，不做 PNG 缩放，也不用 emoji
当图标——医疗告警语境里 emoji 语义不清、跨平台长相还不一样。

着色方式：SVG 文件里写的是 `currentColor`，渲染前按令牌里的语义色替换，
因此同一枚图标能走「主色 / 危险 / 次要文字」等不同语义色，而产品代码里
不出现任何裸色值（色值只存在于 `design-system/tokens.json`）。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from . import theme

#: 图标资源目录（随包分发）。
ICON_DIR = Path(__file__).resolve().parent / "assets" / "icons"


def icon_svg_path(name: str) -> Path:
    """图标文件路径；图标不存在时直接报错，不回落到占位方块。"""

    path = ICON_DIR / f"{name}.svg"
    if not path.is_file():
        raise FileNotFoundError(f"图标资源缺失：{name}（{path}）")
    return path


@lru_cache(maxsize=64)
def _svg_text(name: str) -> str:
    """读 SVG 文本（带缓存）。"""

    return icon_svg_path(name).read_text(encoding="utf-8")


def render_pixmap(name: str, color: str, size: int) -> QPixmap:
    """把一枚图标渲染成指定颜色与尺寸的位图。

    `color` 必须是令牌里取出的色值（`theme.color(...)`），这里只做替换，
    不判断颜色合法性。
    """

    svg = _svg_text(name).replace("currentColor", color)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pixmap = QPixmap(int(size), int(size))
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    return pixmap


def icon(
    name: str,
    color: str | None = None,
    size: int | None = None,
    tokens: dict | None = None,
) -> QIcon:
    """取一枚图标。

    默认颜色是「次要文字」，默认尺寸取令牌 `icon.size.md`。
    """

    tokens = tokens if tokens is not None else theme.cached_tokens()
    color = color or theme.color("text_secondary", tokens=tokens)
    size = int(size if size is not None else theme.token("icon.size.md", tokens))
    return QIcon(render_pixmap(name, color, size))


def icon_pixmap(
    name: str,
    color: str | None = None,
    size: int | None = None,
    tokens: dict | None = None,
) -> QPixmap:
    """取一枚图标的位图（标签、按钮图标位用）。"""

    tokens = tokens if tokens is not None else theme.cached_tokens()
    color = color or theme.color("text_secondary", tokens=tokens)
    size = int(size if size is not None else theme.token("icon.size.md", tokens))
    return render_pixmap(name, color, size)


def available_icons() -> list[str]:
    """随包分发的图标名清单。"""

    return sorted(path.stem for path in ICON_DIR.glob("*.svg"))
