"""桌面主窗口接真实数据验收（Task 13 · M10）。

覆盖：真实批次装载（tests/samples 走完整流水线）、空批次空态、点行→详情
联动、制度依据条带条款引用、300+ 行虚拟滚动不塌、事件表列排序、数值列
右对齐 + 等宽数字、不静默丢事件。
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("PySide6", reason="主窗口验收需要 PySide6")

from PySide6.QtCore import QModelIndex, Qt  # noqa: E402
from PySide6.QtWidgets import QHeaderView  # noqa: E402

from nursing_incident_pattern.anchoring import anchor_events  # noqa: E402
from nursing_incident_pattern.ingest.file_reader import CsvFileReader  # noqa: E402
from nursing_incident_pattern.models import IncidentEvent, IngestStatus, RuleHit, SourceChannel, VerdictStatus  # noqa: E402
from nursing_incident_pattern.ui import app as ui_app  # noqa: E402
from nursing_incident_pattern.ui.batch_view import UNASSIGNED_PATTERN_ID, group_events_by_rule  # noqa: E402
from nursing_incident_pattern.ui.main_window import STATE_EMPTY, STATE_READY, MainWindow  # noqa: E402

PROJECT_DIR = Path(__file__).resolve().parents[1]
SAMPLES = PROJECT_DIR / "tests" / "samples"


@pytest.fixture()
def themed_app(qapp):
    ui_app.apply_theme(qapp)
    yield qapp
    qapp.setStyleSheet("")


@pytest.fixture()
def window(qtbot, themed_app):
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1440, 900)
    win.show()
    return win


def _real_batch():
    """走真实流水线：投递目录 → 事件 → 条款判定。"""

    reader = CsvFileReader(batch_ref="2026Q1-real")
    result = reader.read_batch(SAMPLES, "2026Q1-real")
    hits = anchor_events(result.events)
    return result.events, hits


# -- 真实批次装载 ------------------------------------------------------------


def test_load_batch_with_real_samples(window):
    events, hits = _real_batch()
    summary = window.load_batch("2026Q1-real", events, hits, model_status="未接入")

    assert window.detail_stack.currentIndex() == 0  # 就绪态
    assert window.pattern_model.rowCount() > 0, "真实批次应产出模式族清单"
    assert summary["event_count"] == len(events)
    # 状态栏计数与批次一致
    assert "2026Q1-real" in window.batch_label.text()
    assert f"收事件 {len(events)}" in window.events_label.text()
    assert "未接入" in window.model_label.text()
    # 清单覆盖的事件数 == 读入事件数（不静默丢）
    listed = sum(row.event_count for row in window.pattern_model.rows())
    assert listed == len(events)


def test_undecidable_and_no_basis_go_to_unassigned_bucket(window):
    """拒判（R10）与待确认（no_basis）事件进未归属桶，计数可见。"""

    events, hits = _real_batch()
    groups = group_events_by_rule(events, hits)
    unassigned = next((g for g in groups if g.pattern_id == UNASSIGNED_PATTERN_ID), None)
    assert unassigned is not None, "样例含空经过与无条款事件，应有未归属桶"
    incident_nos = {event.incident_no for event in unassigned.events}
    assert "<EX-007>" in incident_nos, "空事件经过（R10 拒判）应进未归属桶"
    # 未归属桶状态是 pending_info（待人工），不是 draft 硬凑条款
    assert unassigned.status == "pending_info"
    assert unassigned.rule_id == ""


def test_matched_groups_are_draft_status(window):
    """机器产出的条款组一律 draft（状态推进只由人工动作，Task 12）。"""

    events, hits = _real_batch()
    groups = group_events_by_rule(events, hits)
    for group in groups:
        if group.pattern_id != UNASSIGNED_PATTERN_ID:
            assert group.status == "draft"
            assert group.rule_id.startswith("R")


def test_empty_batch_goes_empty_state(window):
    summary = window.load_batch("empty-batch", [], [], model_status="未接入")
    assert window.detail_stack.currentIndex() == 1  # 空态
    assert window.pattern_model.rowCount() == 0
    assert summary["event_count"] == 0
    assert "还没有模式族" in window.pattern_caption.text()


# -- 点行 → 详情联动 ---------------------------------------------------------


def test_selection_updates_detail(window):
    events, hits = _real_batch()
    window.load_batch("2026Q1-real", events, hits)

    # 选中第一个条款组 → 详情填该组
    window.pattern_table.selectRow(0)
    first_id = window.selected_pattern_id()
    assert first_id
    assert window.event_model.rowCount() > 0
    assert window.factor_sentence.text() != "—"
    assert "R" in window.rule_banner.text() or "待补证据" in window.rule_banner.text()
    first_events = {row.incident_no for row in window.event_model.rows()}

    # 换选另一个组 → 详情随之变化，且两组事件不相交（每事件只归首条命中条款组）
    if window.pattern_model.rowCount() > 1:
        window.pattern_table.selectRow(1)
        second_id = window.selected_pattern_id()
        assert second_id != first_id
        second_events = {row.incident_no for row in window.event_model.rows()}
        assert first_events & second_events == set(), "不同模式族的事件集不应相交"


def test_rule_banner_carries_clause_citation(window):
    """制度依据条带条款 ID + 文号 + 原文摘录（条款表是真源）。"""

    events, hits = _real_batch()
    window.load_batch("2026Q1-real", events, hits)
    # 选到第一个条款组（非未归属桶）
    for row in range(window.pattern_model.rowCount()):
        window.pattern_table.selectRow(row)
        if window.selected_pattern_id() != UNASSIGNED_PATTERN_ID:
            text = window.rule_banner.text()
            assert "国卫医发" in text, f"制度依据条应带文号：{text}"
            assert "「" in text and "」" in text, "制度依据条应带原文摘录"
            break


def test_detail_events_carry_source_anchor(window):
    """事件明细行带投递文件行号锚点（Task 45 原文抽屉据此回跳）。"""

    events, hits = _real_batch()
    window.load_batch("2026Q1-real", events, hits)
    window.pattern_table.selectRow(0)
    rows = window.event_model.rows()
    assert rows, "首组应有事件"
    for row in rows:
        if row.source_file:
            assert row.source_line > 0


# -- 虚拟滚动与排序（300+ 行）-----------------------------------------------


def _synthetic_batch(n_events: int = 300):
    """合成一个条款组含 n_events 条事件的批次（压虚拟滚动）。"""

    events = [
        IncidentEvent(
            batch_ref="scroll-batch",
            incident_no=f"<SCROLL-{i:04d}>",
            dept_code="测试科",
            dept_dict_version="",
            reported_at="2026-03-01",
            narrative=f"第{i}条事件：以床号核对身份后发药，未使用两种查对方式。",
            source_channel=SourceChannel.FILE,
            ingest_status=IngestStatus.OK,
            source_file="synthetic.csv",
            source_line=i + 2,
        )
        for i in range(n_events)
    ]
    hits = [
        RuleHit(
            batch_ref="scroll-batch",
            incident_no=event.incident_no,
            dept_code=event.dept_code,
            reported_at=event.reported_at,
            rule_id="R1",
            rule_name="身份查对缺失",
            factor="身份查对方式",
            evidence=event.narrative,
            source_file=event.source_file,
            source_line=event.source_line,
            verdict_status=VerdictStatus.MATCHED,
        )
        for event in events
    ]
    return events, hits


def test_virtual_scroll_300_rows_does_not_collapse(window, qapp, qtbot):
    """300 行：视口只渲染可见行（虚拟滚动），滚到底数据正确，版面不塌。"""

    events, hits = _synthetic_batch(300)
    window.load_batch("scroll-batch", events, hits)
    assert window.event_model.rowCount() == 300

    table = window.event_table
    table.resize(900, 400)
    window.resize(1440, 900)
    window.show()
    qtbot.wait(60)  # 让布局沉降，滚动条范围才稳定
    qapp.processEvents()

    scrollbar = table.verticalScrollBar()
    assert scrollbar is not None
    assert scrollbar.maximum() > 0, "300 行内容应超出视口（否则没触发虚拟滚动）"

    # 滚到底：最后一行在模型里且数据正确
    scrollbar.setValue(scrollbar.maximum())
    qapp.processEvents()
    last_index = window.event_model.index(299, 0)
    assert last_index.isValid()
    assert window.event_model.data(last_index, Qt.ItemDataRole.DisplayRole) == "<SCROLL-0299>"

    # 离屏渲染不塌：结构色在场
    pixmap = window.grab()
    assert pixmap.width() >= 1024 and pixmap.height() >= 680
    from nursing_incident_pattern.ui import theme

    light = theme.cached_tokens()["color"]["light"]

    def qrgb(hex_color):
        return 0xFF000000 | int(hex_color.lstrip("#"), 16)

    sampled = {
        pixmap.toImage().pixel(x, y)
        for x in range(0, pixmap.width(), 4)
        for y in range(0, pixmap.height(), 4)
    }
    assert qrgb(light["surface"]) in sampled
    assert qrgb(light["page_bg"]) in sampled


def test_event_table_sorting(window):
    """事件表列排序：按事件编号升/降序，行序正确。"""

    events, hits = _synthetic_batch(50)
    window.load_batch("scroll-batch", events, hits)
    model = window.event_model

    model.sort(0, Qt.SortOrder.AscendingOrder)
    ascending = [row.incident_no for row in model.rows()]
    assert ascending == sorted(ascending)
    assert ascending[0] == "<SCROLL-0000>"

    model.sort(0, Qt.SortOrder.DescendingOrder)
    descending = [row.incident_no for row in model.rows()]
    assert descending == sorted(descending, reverse=True)
    assert descending[0] == "<SCROLL-0049>"


def test_numeric_columns_right_aligned_and_tnum(window):
    """事件表数值列（上报日期）右对齐 + 等宽数字委托。"""

    from nursing_incident_pattern.ui.delegates import NumericFontDelegate

    events, hits = _synthetic_batch(5)
    window.load_batch("scroll-batch", events, hits)
    date_index = window.event_model.index(0, 2)
    alignment = window.event_model.data(date_index, Qt.ItemDataRole.TextAlignmentRole)
    assert alignment & int(Qt.AlignmentFlag.AlignRight)
    delegate = window.event_table.itemDelegate()
    assert isinstance(delegate, NumericFontDelegate)
    assert 2 in delegate._numeric_columns, "上报日期列应走等宽数字委托"


# -- 分组源单元断言 ----------------------------------------------------------


def test_group_events_by_rule_deterministic_order():
    """分组顺序稳定：条款组按 rule_id，未归属桶最后。"""

    events, hits = _real_batch()
    groups = group_events_by_rule(events, hits)
    rule_ids = [g.rule_id for g in groups if g.pattern_id != UNASSIGNED_PATTERN_ID]
    assert rule_ids == sorted(rule_ids)
    if any(g.pattern_id == UNASSIGNED_PATTERN_ID for g in groups):
        assert groups[-1].pattern_id == UNASSIGNED_PATTERN_ID


def test_no_events_no_groups():
    assert group_events_by_rule([], []) == []
