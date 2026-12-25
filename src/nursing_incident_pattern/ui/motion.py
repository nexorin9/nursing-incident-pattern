"""动效时长解析：系统或应用开关任一命中，四档时长全部归零。

`uis/UI_BASELINE.md` 第六节要求「系统开启减少动态效果时，动效时长归零」。
Web 端用 `@media (prefers-reduced-motion: reduce)`，Qt 没有媒体查询，等价实现是：

* **系统级**：`QStyleHints.animationDuration()` 为 0（macOS「减少动态效果」、
  Windows「动画效果」关闭时，Qt 会把动画时长返回 0）；
* **应用级**：`QSettings` 的 `ui/reduceMotion` 开关（护理部可以按需统一关掉）。

本模块不 import PySide6（除非显式调用 `from_qt`），所以 CLI 运维通道在没装
Qt 的机器上也能跑。窗口层在起 `QPropertyAnimation` 前用 `effective_duration`
换算时长，归零时只保留透明度变化。
"""

from __future__ import annotations

#: 令牌里的四档动效时长（毫秒），与 design-system/tokens.json 的 motion 段一致。
DURATIONS_MS: dict[str, int] = {"dur_1": 120, "dur_2": 180, "dur_3": 240, "dur_4": 320}

#: `QSettings` 里读应用级开关的键。
SETTINGS_KEY = "ui/reduceMotion"


def prefers_reduced_motion(settings_value: bool | None = None, app: object | None = None) -> bool:
    """是否处于「减少动态效果」状态。

    `settings_value`：应用级开关（由 `QSettings.value(SETTINGS_KEY)` 读出）。
    `app`：`QApplication` 实例；给了就顺手读系统级动画时长。

    没有传 `app` 时只看应用级开关——这样在无 Qt 环境（CLI、测试）里也能判定。
    """

    if settings_value:
        return True
    if app is None:
        return False
    try:
        hints = app.styleHints()  # type: ignore[attr-defined]
    except AttributeError:
        return False
    try:
        return int(hints.animationDuration()) == 0
    except (AttributeError, TypeError, ValueError):  # pragma: no cover - 平台差异兜底
        return False


def effective_duration(duration_ms: int, reduced: bool) -> int:
    """把令牌时长换算成实际时长：减少动效时归零（只保留透明度变化）。"""

    return 0 if reduced else int(duration_ms)


def from_qt(app: object | None = None) -> bool:
    """按当前运行环境判定是否减少动态效果（系统级 + 应用级）。"""

    settings_value: bool | None = None
    try:
        from PySide6.QtCore import QSettings
    except ImportError:  # pragma: no cover - 没装 Qt 时只看显式传入值
        QSettings = None  # type: ignore[assignment]
    if QSettings is not None:
        raw = QSettings().value(SETTINGS_KEY, False)
        settings_value = raw in (True, "true", "True", 1, "1")
    return prefers_reduced_motion(settings_value=settings_value, app=app)
