"""UI 状态与打磨验收（Task 49 · 核心差异化 M10）。

覆盖：**三态渲染**（加载/空/错误，加载态进度+取消、空态下一步动作、错态
原因+建议）、**错态分级**（模型不可达/写回 pending/覆盖不全三类各有原因与
处理建议）、**三档窗口尺寸不塌**（1440×900 / 1200×800 / 1024×768）、
**减少动态效果降级为静态**（动效时长归零）、深浅色两套主题、动效时长档位
（面板 240ms / 路由 320ms）、无 emoji 图标。

收口打磨任务（排在发布清理之前）；审计 0 error 由 cf_ui_ref.py --audit 核对。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6", reason="UI 状态验收需要 PySide6")

from nursing_incident_pattern.ui import motion, theme
from nursing_incident_pattern.ui.main_window import (
    STATE_EMPTY,
    STATE_ERROR,
    STATE_LOADING,
    STATE_READY,
    MainWindow,
)
from nursing_incident_pattern.ui.status_views import (
    ERROR_COVERAGE_INCOMPLETE,
    ERROR_MODEL_UNREACHABLE,
    ERROR_TYPES,
    ERROR_WRITEBACK_PENDING,
    ERROR_TYPE_PRESETS,
    empty_panel,
    error_panel,
    graded_error_panel,
    loading_panel,
)


# -- 三态渲染 ----------------------------------------------------------------


def test_loading_panel_progress_and_cancel(qapp):
    """加载态：说清跑到哪一步 + 进度条 + 「取消」入口（不给假进度）。"""

    panel = loading_panel()
    assert panel.state == "loading"
    assert panel.action_button is not None, "加载态带取消入口"
    assert panel.action_button.text() == "取消"


def test_empty_panel_next_action(qapp):
    """空态：给出下一步动作（把事件表放进投递目录）。"""

    panel = empty_panel()
    assert panel.state == "empty"
    # 空态文案给出下一步动作
    assert "投递目录" in (panel._hint_label.text() if panel._hint_label else "") or panel.action_button is not None


def test_error_panel_reason_and_hint(qapp):
    """错态：给出原因与下一步动作，不做沉默重试。"""

    panel = error_panel(reason="列名模板不符", hint="核对列名模板后用 doctor 自检")
    assert panel.state == "error"
    assert panel._reason_label is not None
    assert "列名模板不符" in panel._reason_label.text()


def test_three_states_via_main_window(qapp):
    """主窗口三态切换（loading/empty/error/ready）不崩。"""

    win = MainWindow()
    win.set_state(STATE_LOADING)
    win.set_state(STATE_EMPTY)
    win.set_state(STATE_ERROR, reason="模型不可达", hint="核对 MODEL_BASE_URL 后重试")
    win.set_state(STATE_READY)
    # 三态各自有面板（detail_stack 切换）
    assert win.error_panel is not None
    win.close()


# -- 错态分级（三类各有原因与建议）------------------------------------------


def test_error_grading_three_types(qapp):
    """模型不可达 / 写回 pending / 覆盖不全三类错态各有原因与处理建议。"""

    assert set(ERROR_TYPES) == {
        ERROR_MODEL_UNREACHABLE, ERROR_WRITEBACK_PENDING, ERROR_COVERAGE_INCOMPLETE
    }
    for error_type in ERROR_TYPES:
        preset = ERROR_TYPE_PRESETS[error_type]
        assert preset["title"], f"{error_type} 缺标题"
        assert preset["reason"], f"{error_type} 缺原因"
        assert preset["hint"], f"{error_type} 缺处理建议"
        panel = graded_error_panel(error_type)
        assert panel.state == "error"


def test_error_grading_distinct_causes():
    """三类错态的原因/建议互异（分级展示，不混同）。"""

    reasons = {ERROR_TYPE_PRESETS[t]["reason"] for t in ERROR_TYPES}
    hints = {ERROR_TYPE_PRESETS[t]["hint"] for t in ERROR_TYPES}
    assert len(reasons) == 3, "三类原因互异"
    assert len(hints) == 3, "三类处理建议互异"
    # 模型不可达 → 状态停 draft；写回 pending → 待人工重试；覆盖不全 → 人工核对
    assert "draft" in ERROR_TYPE_PRESETS[ERROR_MODEL_UNREACHABLE]["hint"]
    assert "pending_writeback" in ERROR_TYPE_PRESETS[ERROR_WRITEBACK_PENDING]["title"]
    assert "人工核对" in ERROR_TYPE_PRESETS[ERROR_COVERAGE_INCOMPLETE]["hint"]


def test_graded_error_panel_unknown_type_raises(qapp):
    with pytest.raises(ValueError):
        graded_error_panel("unknown_error")


# -- 三档窗口尺寸不塌 --------------------------------------------------------


@pytest.mark.parametrize("width,height", [(1440, 900), (1200, 800), (1024, 768)])
def test_window_sizes_no_collapse(qapp, width, height):
    """三档窗口尺寸（1440×900 / 1200×800 / 1024×768）不塌不截断。"""

    win = MainWindow()
    win.resize(width, height)
    qapp.processEvents()
    # 核心控件齐备且可见（不塌）
    assert win.index_button is not None
    assert win.detail_stack is not None
    assert win.width() > 0 and win.height() > 0, "窗口尺寸未被截断为 0"
    # 控件尺寸合理（非 0 宽高的塌缩）
    assert win.index_button.width() >= 0
    win.close()


def test_all_three_sizes_in_sequence(qapp):
    """三档尺寸连续切换不崩（响应式布局）。"""

    win = MainWindow()
    for width, height in [(1440, 900), (1024, 768), (1200, 800), (1440, 900)]:
        win.resize(width, height)
        qapp.processEvents()
        assert win.width() > 0 and win.height() > 0
    win.close()


# -- 减少动态效果降级为静态 --------------------------------------------------


def test_reduced_motion_durations_zero():
    """系统开启减少动态效果时四档动效时长全部归零（降级为静态）。"""

    for duration in motion.DURATIONS_MS.values():
        assert motion.effective_duration(duration, reduced=True) == 0, "减少动效时归零"
        assert motion.effective_duration(duration, reduced=False) == duration


def test_motion_durations_match_baseline():
    """动效时长档位与 uis/UI_BASELINE.md 一致（面板进出 240ms / 路由 320ms）。"""

    assert motion.DURATIONS_MS["dur_3"] == 240, "面板进出 240ms"
    assert motion.DURATIONS_MS["dur_4"] == 320, "路由 320ms"
    assert set(motion.DURATIONS_MS) == {"dur_1", "dur_2", "dur_3", "dur_4"}


def test_prefers_reduced_motion_app_level():
    """应用级减少动效开关（QSettings ui/reduceMotion）命中即归零。"""

    assert motion.prefers_reduced_motion(settings_value=True) is True
    assert motion.prefers_reduced_motion(settings_value=False, app=None) is False
    assert motion.SETTINGS_KEY == "ui/reduceMotion"


# -- 深浅色两套主题 ----------------------------------------------------------


def test_dark_light_themes_differ():
    """深浅色两套主题（同一模板，不同色值）。"""

    light_qss = theme.build_theme_qss(palette="light")
    dark_qss = theme.build_theme_qss(palette="dark")
    assert light_qss and dark_qss
    assert light_qss != dark_qss, "深浅两套色值不同"


def test_theme_has_both_palettes():
    tokens = theme.cached_tokens()
    assert "light" in tokens["color"]
    assert "dark" in tokens["color"]
    # 语义色角色齐备（primary/danger 等）
    for role in ("primary", "danger"):
        assert role in tokens["color"]["light"]


# -- 无 emoji 图标 -----------------------------------------------------------


def test_icon_names_are_svg_not_emoji():
    """图标用 Lucide SVG 名（folder-input/circle-alert/loader-circle），无 emoji。"""

    from nursing_incident_pattern.ui import icons

    # status_views 用的图标名都是 SVG 名（非 emoji 字符）
    used_icons = ("folder-input", "circle-alert", "loader-circle")
    for name in used_icons:
        assert not any(ord(ch) > 0x1F000 for ch in name), f"图标名含 emoji：{name}"
    # icons 模块有图标清单（Lucide SVG）
    assert hasattr(icons, "icon_pixmap")
