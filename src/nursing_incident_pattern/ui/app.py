"""桌面应用启动：建 QApplication、挂主题、起主窗口。

窗口是本项目的现场入口（托盘常驻那部分留给后续任务），CLI 只作运维通道。
主题在启动时由令牌即时渲染，不读磁盘上的 `theme.qss`——改了令牌就一定
生效，不会出现「代码里的界面比令牌旧」的漂移。
"""

from __future__ import annotations

import sys

from . import theme


def build_application(argv: list[str] | None = None) -> object:
    """建 QApplication（已存在时复用）。"""

    from PySide6.QtWidgets import QApplication

    existing = QApplication.instance()
    if existing is not None:
        return existing
    app = QApplication(list(argv if argv is not None else sys.argv))
    app.setApplicationName("护理不良事件模式分析")
    app.setApplicationDisplayName("护理不良事件模式分析")
    app.setOrganizationName("护理部")
    return app


def apply_theme(app: object, palette: str = "light") -> str:
    """把令牌渲染成 QSS 挂到应用上，返回挂上去的 QSS 文本。"""

    tokens = theme.cached_tokens()
    qss_text = theme.build_theme_qss(tokens, palette=palette)
    app.setStyleSheet(qss_text)  # type: ignore[attr-defined]
    return qss_text


def create_main_window(tokens: dict | None = None):
    """造主窗口。"""

    from .main_window import MainWindow

    return MainWindow(tokens=tokens)


def main(argv: list[str] | None = None) -> int:
    """起窗口并进入事件循环。"""

    app = build_application(argv)
    apply_theme(app)
    window = create_main_window()
    window.show()
    return int(app.exec())
