"""界面测试的本地夹具兜底。

pytest-qt 提供 `qapp` / `qtbot` 两个夹具；本环境离线装不上它，但既有界面
验收（Task 3 起）已经依赖这两个夹具。这里提供一个**最小兼容实现**：

* 仅在确实没有 pytest-qt 时才注册，避免与真实插件冲突；
* `qapp` 复用进程内唯一 `QApplication`（offscreen 平台由根 conftest 固定）；
* `qtbot` 只实现本仓测试用到的三件事：`addWidget`（登记以便收尾关闭）、
  `wait`（跑事件循环等待）、`mouseMove`（走 `QTest.mouseMove` 真实路径）。

这不是产品代码，只是测试运行器的依赖替身；产品行为不受影响。
"""

from __future__ import annotations

import sys

import pytest

try:  # 真实插件在位时完全让路，不重复定义夹具
    import pytestqt  # noqa: F401

    _HAS_PYTEST_QT = True
except ImportError:  # pragma: no cover - 取决于运行环境
    _HAS_PYTEST_QT = False

if not _HAS_PYTEST_QT:
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    @pytest.fixture(scope="session")
    def qapp():
        """进程内唯一 QApplication（offscreen）。"""

        app = QApplication.instance()
        if app is None:
            app = QApplication(sys.argv)
        yield app
        # 会话结束不主动 quit：offscreen 下残留窗口由 OS 回收，
        # 主动 quit 反而会让后续夹具拿到已销毁的实例。

    class _MinimalQtBot:
        """pytest-qt `QtBot` 的最小子集。"""

        def __init__(self) -> None:
            self._widgets: list = []

        def addWidget(self, widget) -> None:  # noqa: N802 - 对齐 pytest-qt 命名
            self._widgets.append(widget)

        def wait(self, ms: int, stop_condition=None) -> None:  # noqa: N803
            loop = QEventLoop()
            QTimer.singleShot(ms, loop.quit)
            loop.exec()

        def mouseMove(self, widget, point) -> None:  # noqa: N802
            QTest.mouseMove(widget, point)

        def mouseClick(self, widget, point=None, *, button=None, delay=-1) -> None:  # noqa: N802
            from PySide6.QtCore import QPoint, Qt

            pos = point if point is not None else QPoint(widget.width() // 2, widget.height() // 2)
            btn = button if button is not None else Qt.MouseButton.LeftButton
            QTest.mouseClick(widget, btn, Qt.MouseButton.NoButton, pos)

    @pytest.fixture
    def qtbot():
        bot = _MinimalQtBot()
        yield bot
        for widget in bot._widgets:
            try:
                widget.close()
            except RuntimeError:  # pragma: no cover - C++ 对象已析构
                pass
