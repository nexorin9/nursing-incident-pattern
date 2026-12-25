"""原文抽屉验收（Task 45 · 核心差异化 M10）。

覆盖：**行号锚点正确**（source_file:source_line（列名））、**上一条/下一条
切换可用**（循环）、**被脱敏扫描拒收的事件不进抽屉**（ingest_status=
rejected 过滤）、点事件行定位、抽屉 UI offscreen 渲染（原文片段 + 锚点 +
位置计数 + 切换按钮）、证据行记录字段齐备、原文片段只显示脱敏后文本。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6", reason="原文抽屉验收需要 PySide6")

from nursing_incident_pattern.ui.evidence_drawer import (  # noqa: E402
    DEFAULT_COLUMN,
    EvidenceDrawer,
    EvidenceDrawerModel,
    EvidenceEntry,
    entries_from_extractions,
)


def _entry(
    no: str,
    line: int,
    sentence: str,
    file: str = "incidents.csv",
    batch: str = "2026Q1",
    dept: str = "D01",
    rejected: bool = False,
) -> EvidenceEntry:
    return EvidenceEntry(
        incident_no=no,
        source_line=line,
        evidence_sentence=sentence,
        source_file=file,
        batch_ref=batch,
        dept_code=dept,
        rejected=rejected,
    )


# -- 行号锚点正确 ------------------------------------------------------------


def test_anchor_format_source_file_line_column():
    """行号锚点 = source_file:source_line（列名），对应投递文件行号与列名。"""

    entry = _entry("E001", 2, "以床号核对身份", file="incidents.csv")
    assert entry.anchor == "incidents.csv:2（事件经过）"
    assert DEFAULT_COLUMN == "事件经过"


def test_model_anchor_text_current():
    model = EvidenceDrawerModel([_entry("E001", 5, "腕带未佩戴", file="batch_a.csv")])
    model.select("E001")
    assert model.anchor_text() == "batch_a.csv:5（事件经过）"


def test_anchor_differs_per_entry():
    entries = [_entry("E001", 2, "句一"), _entry("E002", 9, "句二", file="other.csv")]
    model = EvidenceDrawerModel(entries)
    model.select("E001")
    anchor1 = model.anchor_text()
    model.select("E002")
    anchor2 = model.anchor_text()
    assert anchor1 != anchor2
    assert "2（" in anchor1 and "9（" in anchor2


# -- 上一条/下一条切换可用 ----------------------------------------------------


def test_switching_next_prev_cyclic():
    entries = [_entry(f"E{i}", i + 1, f"句{i}") for i in range(3)]
    model = EvidenceDrawerModel(entries)
    model.select_index(0)
    assert model.current().incident_no == "E0"
    model.next()
    assert model.current().incident_no == "E1"
    model.next()
    assert model.current().incident_no == "E2"
    model.next()  # 循环回首
    assert model.current().incident_no == "E0"
    model.prev()  # 循环回尾
    assert model.current().incident_no == "E2"


def test_switching_position_tracking():
    model = EvidenceDrawerModel([_entry(f"E{i}", i + 1, f"句{i}") for i in range(3)])
    assert model.current_index() == -1
    model.select("E0")
    assert model.current_index() == 0
    model.next()
    assert model.current_index() == 1
    assert model.count() == 3


def test_switching_empty_model_no_crash():
    model = EvidenceDrawerModel([])
    assert model.next() is None
    assert model.prev() is None
    assert model.current() is None
    assert model.count() == 0


# -- 拒收事件不进抽屉 --------------------------------------------------------


def test_rejected_events_not_in_drawer():
    """被脱敏扫描拒收的事件（rejected=True）不进入抽屉证据列表。"""

    entries = [
        _entry("E001", 2, "腕带未佩戴"),
        _entry("E002", 3, "姓名: 张三 未查对", rejected=True),  # 拒收（含 PII）
        _entry("E003", 4, "交接班未签字"),
    ]
    model = EvidenceDrawerModel(entries)
    # 抽屉只见 2 条（拒收的 E002 被过滤）
    assert model.count() == 2
    assert model.rejected_count == 1
    visible_ids = {e.incident_no for e in model.entries}
    assert visible_ids == {"E001", "E003"}
    assert "E002" not in visible_ids, "拒收事件不进抽屉"


def test_rejected_event_not_selectable():
    """拒收事件定位不到（不在抽屉列表）。"""

    entries = [
        _entry("E001", 2, "腕带未佩戴"),
        _entry("E002", 3, "含 PII", rejected=True),
    ]
    model = EvidenceDrawerModel(entries)
    assert model.select("E002") is False, "拒收事件定位不到"
    assert model.current() is None
    assert model.select("E001") is True


def test_rejected_not_shown_in_switching():
    """切换只在可见证据（非拒收）里循环。"""

    entries = [
        _entry("E001", 2, "句一"),
        _entry("E002", 3, "句二", rejected=True),  # 拒收
        _entry("E003", 4, "句三"),
    ]
    model = EvidenceDrawerModel(entries)
    model.select("E001")
    model.next()  # E001 → E003（跳过拒收的 E002）
    assert model.current().incident_no == "E003"


# -- 点事件行定位 ------------------------------------------------------------


def test_select_incident_locates_evidence():
    entries = [_entry(f"E{i}", i + 1, f"句{i}") for i in range(3)]
    model = EvidenceDrawerModel(entries)
    assert model.select("E2") is True
    assert model.current().incident_no == "E2"
    assert model.current().source_line == 3


def test_select_unknown_incident_returns_false():
    model = EvidenceDrawerModel([_entry("E001", 2, "句")])
    assert model.select("E999") is False


# -- 证据行记录字段齐备 ------------------------------------------------------


def test_entry_fields_complete():
    entry = _entry("E007", 12, "危急值延迟报告", file="qc.csv", batch="2026Q2", dept="ICU")
    assert entry.incident_no == "E007"
    assert entry.source_line == 12
    assert entry.evidence_sentence == "危急值延迟报告"
    assert entry.source_file == "qc.csv"
    assert entry.batch_ref == "2026Q2"
    assert entry.dept_code == "ICU"
    assert entry.column == DEFAULT_COLUMN


def test_entries_from_extractions_marks_rejected():
    """从 EventExtraction 构建条目，拒收事件号标 rejected（不进抽屉）。"""

    class _Factor:
        def __init__(self, rule_id, sentence):
            self.rule_id = rule_id
            self.evidence_sentence = sentence

    class _Extraction:
        def __init__(self, no, line, file, batch, factors):
            self.incident_no = no
            self.source_line = line
            self.source_file = file
            self.batch_ref = batch
            self.factors = factors

    extractions = [
        _Extraction("E001", 2, "s.csv", "2026Q1", (_Factor("R1", "腕带未佩戴"),)),
        _Extraction("E002", 3, "s.csv", "2026Q1", (_Factor("R4", "交接班未签字"),)),
    ]
    entries = entries_from_extractions(extractions, rejected_incident_nos={"E002"})
    assert len(entries) == 2
    by_no = {e.incident_no: e for e in entries}
    assert by_no["E001"].rejected is False
    assert by_no["E002"].rejected is True
    model = EvidenceDrawerModel(entries)
    assert model.count() == 1  # E002 拒收被过滤
    assert model.rejected_count == 1


# -- 抽屉 UI offscreen 渲染 --------------------------------------------------


def test_drawer_renders_current_entry(qapp):
    """抽屉渲染当前证据：原文片段 + 行号锚点 + 位置计数。"""

    model = EvidenceDrawerModel(
        [_entry("E001", 2, "以床号核对身份"), _entry("E002", 3, "腕带未佩戴")]
    )
    drawer = EvidenceDrawer(model)
    drawer.select_incident("E001")
    assert drawer.displayed_text() == "以床号核对身份", "原文片段显示脱敏后文本"
    assert "incidents.csv:2（事件经过）" in drawer.anchor_text(), "行号锚点"
    assert drawer.position_text() == "1/2"


def test_drawer_next_prev_buttons(qapp):
    """上一条/下一条按钮切换可用。"""

    model = EvidenceDrawerModel(
        [_entry(f"E{i}", i + 1, f"句{i}") for i in range(3)]
    )
    drawer = EvidenceDrawer(model)
    drawer.select_incident("E0")
    assert drawer.position_text() == "1/3"
    drawer._next_button.click()
    assert drawer.position_text() == "2/3"
    assert drawer.displayed_text() == "句1"
    drawer._next_button.click()
    drawer._next_button.click()  # 循环回首
    assert drawer.position_text() == "1/3"
    drawer._prev_button.click()  # 循环回尾
    assert drawer.position_text() == "3/3"


def test_drawer_empty_state(qapp):
    """空抽屉（无证据）不崩，显示未选择 + 0/0。"""

    model = EvidenceDrawerModel([])
    drawer = EvidenceDrawer(model)
    assert "未选择" in drawer.anchor_text() or drawer.displayed_text() == ""
    assert drawer.position_text() == "0/0"
    assert not drawer._next_button.isEnabled()


def test_drawer_rejected_not_rendered(qapp):
    """拒收事件不在抽屉（即使定位它）。"""

    model = EvidenceDrawerModel(
        [_entry("E001", 2, "腕带未佩戴"), _entry("E002", 3, "含 PII", rejected=True)]
    )
    drawer = EvidenceDrawer(model)
    assert drawer.select_incident("E002") is False, "拒收事件定位不到"
    assert drawer.position_text() == "0/1"  # 只有 E001 可见，但未选中
    drawer.select_incident("E001")
    assert drawer.position_text() == "1/1"
