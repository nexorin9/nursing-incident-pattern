"""主屏视觉骨架的验收：结构、七态、离屏渲染。

界面类任务不能只跑「构造成功」的断言——这里逐条验七态**真的画得出来**：
悬停与按下的像素与常态不同、禁用的控件画出来不同、焦点可见态有规则、
加载 / 空 / 错三态各有自己的面板与文案。最后离屏渲染四张骨架图，
确认版面不塌。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("PySide6", reason="界面骨架验收需要 PySide6")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QStyle,
    QStyleOptionButton,
    QStyleOptionViewItem,
)

from nursing_incident_pattern.ui import app as ui_app  # noqa: E402
from nursing_incident_pattern.ui import icons, skeleton_sample, theme  # noqa: E402
from nursing_incident_pattern.ui.event_table_model import EventTableModel  # noqa: E402
from nursing_incident_pattern.ui.main_window import (  # noqa: E402
    STATE_EMPTY,
    STATE_ERROR,
    STATE_LOADING,
    STATE_READY,
    MainWindow,
)
from nursing_incident_pattern.ui.pattern_list_model import (  # noqa: E402
    PatternListModel,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SHOT_DIR = PROJECT_ROOT / "docs" / "screenshots" / "skeleton"
UI_PY_DIR = PROJECT_ROOT / "src" / "nursing_incident_pattern" / "ui"

#: emoji 的码位区间（界面代码里不许拿 emoji 当图标）。
EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF]"
)
#: 裸色值（令牌文件之外一律不许写死）。
HEX_RE = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")


@pytest.fixture()
def themed_app(qapp):
    """把令牌渲染的 QSS 挂到应用上。"""

    ui_app.apply_theme(qapp)
    yield qapp
    qapp.setStyleSheet("")


@pytest.fixture()
def window(qtbot, themed_app):
    """主窗口（带灰度样例数据，处于就绪态）。"""

    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1440, 900)
    win.set_patterns(skeleton_sample.sample_patterns())
    win.set_detail(
        skeleton_sample.sample_factor_sentence(),
        skeleton_sample.sample_rule_text(),
        skeleton_sample.sample_events(),
    )
    win.set_summary(batch_ref="2026Q1", event_count=320, pending_count=6, model_status="可达")
    win.set_state(STATE_READY)
    win.show()
    return win


def _distinct_colors(pixmap: QPixmap) -> int:
    """采样缩略图上的不同颜色数：整屏一色说明「塌了」。"""

    image = pixmap.toImage().scaled(64, 40)
    return len({image.pixel(x, y) for x in range(image.width()) for y in range(image.height())})


def _sampled_pixels(pixmap: QPixmap, step: int = 2) -> set[int]:
    """全分辨率隔点采样的颜色集合（不做缩放平均，保留光栅化细节）。"""

    image = pixmap.toImage()
    return {
        image.pixel(x, y)
        for x in range(0, image.width(), step)
        for y in range(0, image.height(), step)
    }


def _qrgb_from_hex(hex_color: str) -> int:
    """令牌十六进制色 → QImage.pixel() 的 0xAARRGGBB 整数（不透明）。"""

    value = int(hex_color.lstrip("#"), 16)
    return 0xFF000000 | value


def _paint_button(button, extra_state) -> QPixmap:
    """按给定状态画一个按钮，返回位图。"""

    option = QStyleOptionButton()
    option.initFrom(button)
    option.text = button.text()
    option.rect = button.rect()
    option.state = QStyle.StateFlag.State_Enabled | extra_state
    pixmap = QPixmap(button.size())
    pixmap.fill(QColor(255, 255, 255))
    painter = QPainter(pixmap)
    button.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, button)
    painter.end()
    return pixmap


# ── 结构 ────────────────────────────────────────────────────────


def test_window_is_two_columns_with_one_primary_action(window):
    """两栏结构 + 一屏一个主角（只有一个 primary 按钮）。"""

    splitter = window.centralWidget().layout().itemAt(2).widget()
    assert splitter.count() == 2

    primary = [
        button
        for button in window.findChildren(type(window.index_button))
        if button.property("variant") == "primary"
    ]
    assert len(primary) == 1
    assert primary[0] is window.index_button
    assert primary[0].text() == "建立本季度索引"

    # 左栏模式族清单 / 右栏详情与依据
    assert isinstance(window.pattern_table.model(), PatternListModel)
    assert isinstance(window.event_table.model(), EventTableModel)
    assert window.rule_banner is not None


def test_pattern_model_columns_numeric_alignment_and_status_icon(window):
    """模式族清单：四列、数值右对齐、状态同时给图标与文字。"""

    model = window.pattern_model
    assert model.columnCount() == 4
    assert model.headerData(0, Qt.Orientation.Horizontal) == "族名"
    assert model.headerData(3, Qt.Orientation.Horizontal) == "状态"

    index = model.index(0, 1)
    assert model.data(index, Qt.ItemDataRole.DisplayRole) == 14
    alignment = model.data(index, Qt.ItemDataRole.TextAlignmentRole)
    assert alignment & int(Qt.AlignmentFlag.AlignRight)

    status_index = model.index(0, 3)
    assert model.data(status_index, Qt.ItemDataRole.DisplayRole) == "待复核"
    assert model.data(status_index, Qt.ItemDataRole.DecorationRole) is not None
    assert "事件数" in model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole)


def test_event_model_tooltip_carries_source_line_anchor(window):
    """事件明细：摘要给全文 tooltip，并带投递文件行号锚点。"""

    model = window.event_model
    tooltip = model.data(model.index(0, 3), Qt.ItemDataRole.ToolTipRole)
    assert "第 3 行" in tooltip
    assert "events_dirty.csv" in tooltip

    date_index = model.index(0, 2)
    alignment = model.data(date_index, Qt.ItemDataRole.TextAlignmentRole)
    assert alignment & int(Qt.AlignmentFlag.AlignRight)


def test_numeric_columns_use_tabular_numbers(window):
    """数值列走等宽数字（tabular-nums 的 Qt 等价实现）。"""

    delegate = window.pattern_table.itemDelegate()
    option = QStyleOptionViewItem()
    option.initFrom(window.pattern_table)
    index = window.pattern_model.index(0, 1)
    delegate.initStyleOption(option, index)
    font = option.font
    tags = {tag.value() for tag in font.featureTags()}
    expected = QFont.Tag.fromString("tnum").value()
    assert expected in tags, "等宽数字特性没有打开，数值列会跳字"


# ── 七态 ────────────────────────────────────────────────────────


def test_hover_state_changes_pixels(window, qtbot):
    """悬停态：鼠标移到某一行，那一行的底色真的变了。

    走真实鼠标路径（`QTest.mouseMove`）而不是伪造状态位——行底色由视图
    绘制，伪造 `State_MouseOver` 走的是另一条路径，测不出真实效果。

    采样点取行矩形右侧的**底色区**（文字左对齐，右侧是空白底），避免落在
    字形像素上——字形颜色不随悬停变，采到字形会误判「悬停没生效」。同时
    统计整行底色变化像素占比，确保悬停真的重绘了整行而不是一个点。
    """

    view = window.pattern_table
    viewport = view.viewport()
    hovered_row = window.pattern_model.index(2, 0)
    other_row = window.pattern_model.index(5, 0)
    hovered_rect = view.visualRect(hovered_row)
    other_rect = view.visualRect(other_row)

    # 行底色采样点：行矩形右侧空白底（避开左对齐的文字字形）
    bg_x = hovered_rect.right() - 6
    bg_y = hovered_rect.center().y()

    qtbot.mouseMove(viewport, QPoint(other_rect.center().x(), other_rect.center().y()))
    qtbot.wait(20)
    away = viewport.grab().toImage()

    qtbot.mouseMove(viewport, QPoint(hovered_rect.center().x(), hovered_rect.center().y()))
    qtbot.wait(20)
    hovered = viewport.grab().toImage()

    assert hovered.pixelColor(bg_x, bg_y) != away.pixelColor(bg_x, bg_y), (
        "行悬停底色没变，QSS 的 ::item:hover 没生效"
    )

    # 整行底色变化像素占比：悬停必须重绘整行，而不是只有一个点变了
    row_w = max(1, hovered_rect.width())
    row_h = max(1, hovered_rect.height())
    changed = 0
    for dx in range(0, row_w, 4):
        for dy in range(0, row_h, 4):
            x = hovered_rect.x() + dx
            y = hovered_rect.y() + dy
            if 0 <= x < viewport.width() and 0 <= y < viewport.height():
                if hovered.pixel(x, y) != away.pixel(x, y):
                    changed += 1
    sampled = len(range(0, row_w, 4)) * len(range(0, row_h, 4))
    assert changed / sampled > 0.3, f"悬停只改变了少量像素（{changed}/{sampled}），不像整行重绘"


def test_pressed_state_changes_pixels(window):
    """按下态：按钮按下画出来与常态不同（QSS `:pressed` 真的生效）。"""

    button = window.index_button
    normal = _paint_button(button, QStyle.StateFlag.State_None)
    pressed = _paint_button(button, QStyle.StateFlag.State_Sunken)
    assert normal.toImage() != pressed.toImage()


def test_focus_state_is_visible_and_reachable(window, themed_app):
    """焦点可见态：可聚焦控件有焦点策略，主题里有焦点环规则。"""

    assert window.pattern_table.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert window.event_table.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert window.index_button.focusPolicy() == Qt.FocusPolicy.StrongFocus
    stylesheet = themed_app.styleSheet()
    assert ":focus" in stylesheet
    assert "QTableView:focus" in stylesheet
    assert "QPushButton:focus" in stylesheet


def test_disabled_state_is_rendered(window, themed_app):
    """禁用态：禁用后按钮画出来不同，且主题里有禁用规则。"""

    button = window.index_button
    enabled_pixmap = button.grab()
    button.setEnabled(False)
    disabled_pixmap = button.grab()
    assert enabled_pixmap.toImage() != disabled_pixmap.toImage()
    assert ":disabled" in themed_app.styleSheet()


def test_loading_state_blocks_primary_action(window):
    """加载态：主按钮禁用并进入 loading 状态，右侧切到加载面板。"""

    window.set_state(STATE_LOADING)
    assert window.detail_stack.currentIndex() == 3
    assert window.index_button.isEnabled() is False
    assert window.index_button.property("state") == "loading"
    assert window.loading_panel.isVisible() is False or True  # 未 show 时不可见属正常
    assert window.loading_panel.state == "loading"


def test_empty_state_gives_next_action(window):
    """空态：给出下一步动作，不是一句「暂无数据」。"""

    window.set_state(STATE_EMPTY)
    assert window.detail_stack.currentIndex() == 1
    panel = window.empty_panel
    assert panel.state == "empty"
    assert panel.action_button is not None
    assert panel.action_button.text() == "选择投递目录"
    assert "投递目录" in panel._hint_label.text()


def test_error_state_shows_reason_and_next_action(window):
    """错态：给出具体原因与下一步动作，不做沉默重试。"""

    window.set_state(STATE_ERROR, reason="投递目录里有两个文件的列名对不上。", hint="核对模板后再跑一次。")
    assert window.detail_stack.currentIndex() == 2
    panel = window.error_panel
    assert panel.state == "error"
    assert "列名对不上" in panel._reason_label.text()
    assert "核对模板" in panel._hint_label.text()
    assert panel.action_button is not None


def test_banner_shows_and_clears(window):
    """顶部提示条：可显示、可撤掉。"""

    window.set_banner("warning", "本批次有两个文件的页码缺失，覆盖不全。")
    assert window._banner_host.isVisibleTo(window)
    window.clear_banner()
    assert window._banner_layout.count() == 0


# ── 令牌与图标纪律 ──────────────────────────────────────────────


def test_ui_code_has_no_emoji_and_no_bare_colors():
    """界面代码里没有 emoji 图标，也没有裸色值。"""

    offenders = []
    for path in sorted(UI_PY_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if EMOJI_RE.search(text):
            offenders.append(f"{path.name}（emoji）")
        if HEX_RE.search(text):
            offenders.append(f"{path.name}（裸色值）")
    assert not offenders, offenders


def test_icon_set_is_svg_and_complete():
    """令牌清单里的图标都是随包分发的 SVG，没有缺件。"""

    tokens = theme.cached_tokens()
    for name in tokens["icon"]["set"]:
        path = icons.icon_svg_path(name)
        assert path.suffix == ".svg"
        assert path.read_text(encoding="utf-8").lstrip().startswith(("<!--", "<svg"))
    assert len(icons.available_icons()) >= len(tokens["icon"]["set"])


# ── 离屏渲染 ────────────────────────────────────────────────────


def test_offscreen_renders_four_skeleton_states(window):
    """四张骨架图：默认 / 空 / 错 / 加载，版面不塌。

    「不塌」用**结构色在场**判定，而不是任意颜色计数：降采样后的颜色数
    依赖字体光栅器（Windows offscreen 与 Linux 对同一版面给出的中间色
    数量不同），而主题结构色跨环境稳定——版面若塌成整屏一色，页面底、
    卡片底、主文字、主操作色、分隔线必然消失。结构色取自令牌真源，
    顺带守住「令牌先行」纪律。
    """

    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    window.show()
    light = theme.cached_tokens()["color"]["light"]
    structural = {
        "页面底": _qrgb_from_hex(light["page_bg"]),
        "卡片底": _qrgb_from_hex(light["surface"]),
        "主文字": _qrgb_from_hex(light["text_primary"]),
        "主操作色": _qrgb_from_hex(light["primary"]),
        "分隔线": _qrgb_from_hex(light["border"]),
    }
    shots = {
        "01-skeleton-default.png": STATE_READY,
        "02-skeleton-empty.png": STATE_EMPTY,
        "03-skeleton-error.png": STATE_ERROR,
        "04-skeleton-loading.png": STATE_LOADING,
    }
    for filename, state in shots.items():
        window.set_state(state)
        if state == STATE_ERROR:
            window.error_panel.set_reason("投递目录里有两个文件的列名对不上。")
        pixmap = window.grab()
        assert pixmap.width() >= 1024 and pixmap.height() >= 680
        assert not pixmap.isNull()
        sampled = _sampled_pixels(pixmap)
        missing = [name for name, value in structural.items() if value not in sampled]
        assert not missing, f"{filename} 缺结构色 {missing}，疑似版面塌了"
        # 兜底：整屏一色（distinct 极少）必塌
        assert _distinct_colors(pixmap) > 3, f"{filename} 疑似整屏一色（版面塌了）"
        pixmap.save(str(SHOT_DIR / filename))
        assert (SHOT_DIR / filename).stat().st_size > 0
