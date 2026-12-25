"""导出《护理不良事件模式分析表》xlsx 验收（Task 48 · 核心差异化 M10）。

覆盖：**四页签齐备**（模式族/证据明细/条款依据/拒判清单）、**模式族页行数
== 模式族数**、**再次打开可读且关键列非空**、表头冻结、数值右对齐 + 长文本
换行、**待确认族进拒判清单页并写明候选条款**、条款依据页覆盖 R1–R10、
证据明细页列齐备。
"""

from __future__ import annotations

import pytest

openpyxl = pytest.importorskip("openpyxl", reason="xlsx 导出需要 openpyxl")

from openpyxl import load_workbook

from nursing_incident_pattern.export.report_xlsx import (
    KIND_PENDING_CONFIRMATION,
    KIND_REJECTED_EVENT,
    SHEETS,
    SHEET_CLAUSES,
    SHEET_EVIDENCE,
    SHEET_PATTERNS,
    SHEET_REJECTS,
    ClauseBasisRow,
    EvidenceDetailRow,
    PatternFamilyRow,
    RejectListRow,
    default_clause_rows,
    export_pattern_analysis_xlsx,
    read_back,
)
from nursing_incident_pattern.rules import RULES


def _sample_data():
    pattern_families = [
        PatternFamilyRow("PAT-R1-001", "身份查对缺失族", 12, ("心内科", "神经外科"), ("R1",), "confirmed"),
        PatternFamilyRow("PAT-R4-002", "交接班记录族", 8, ("ICU",), ("R4",), "pending_review"),
        PatternFamilyRow("PAT-R7-003", "危急值核对族", 3, ("急诊科",), ("R7",), "draft"),
    ]
    evidence_details = [
        EvidenceDetailRow("E001", "心内科", 2, "以床号核对身份，未用腕带", "R1"),
        EvidenceDetailRow("E002", "ICU", 5, "交接班记录未签字", "R4"),
        EvidenceDetailRow("E003", "急诊科", 9, "危急值未双人核对", "R7"),
    ]
    reject_rows = [
        RejectListRow(KIND_REJECTED_EVENT, "R5 缺住院级别字段", "待补：住院级别结构化字段", incident_no="E004"),
        RejectListRow(
            KIND_PENDING_CONFIRMATION,
            "匹配不到 R1–R9 任一条款，待人工判读",
            "候选条款：R7（危急值双人核对与通知医师）",
            pattern_id="PAT-NOBASIS-001",
        ),
    ]
    return pattern_families, evidence_details, reject_rows


# -- 四页签齐备 --------------------------------------------------------------


def test_export_four_sheets(tmp_path):
    """四页签齐备（模式族/证据明细/条款依据/拒判清单）。"""

    pf, ed, rr = _sample_data()
    out = tmp_path / "analysis.xlsx"
    result_path = export_pattern_analysis_xlsx(out, pf, ed, rr)
    assert result_path == out
    assert out.is_file()
    data = read_back(out)
    assert set(data.keys()) == set(SHEETS), "四页签齐备"
    for sheet in SHEETS:
        assert sheet in data
        assert len(data[sheet]) >= 1, f"{sheet} 页签空"


def test_sheet_names_are_hospital_colloquial(tmp_path):
    pf, ed, rr = _sample_data()
    out = tmp_path / "analysis.xlsx"
    export_pattern_analysis_xlsx(out, pf, ed, rr)
    wb = load_workbook(out)
    assert wb.sheetnames == ["模式族", "证据明细", "条款依据", "拒判清单"]


# -- 模式族页行数 == 模式族数 ------------------------------------------------


def test_pattern_family_row_count_matches(tmp_path):
    """导出行数与模式族数一致。"""

    pf, ed, rr = _sample_data()
    out = tmp_path / "analysis.xlsx"
    export_pattern_analysis_xlsx(out, pf, ed, rr)
    data = read_back(out)
    pattern_rows = data[SHEET_PATTERNS]
    # 首行表头 + 数据行
    assert len(pattern_rows) - 1 == len(pf), "模式族页数据行数 == 模式族数"
    assert len(pattern_rows[0]) == 6, "模式族页 6 列（族id/名称/事件数/科室/条款/状态）"


# -- 再次打开可读且关键列非空 ------------------------------------------------


def test_reopen_key_columns_nonempty(tmp_path):
    """再次打开校验：关键列非空。"""

    pf, ed, rr = _sample_data()
    out = tmp_path / "analysis.xlsx"
    export_pattern_analysis_xlsx(out, pf, ed, rr)
    data = read_back(out)

    # 模式族页关键列（族ID/族名/状态）非空
    for row in data[SHEET_PATTERNS][1:]:
        assert row[0], "模式族ID 非空"
        assert row[1], "族名 非空"
        assert row[5], "状态 非空"
    # 证据明细页关键列（事件编号/原文句/条款ID）非空
    for row in data[SHEET_EVIDENCE][1:]:
        assert row[0], "事件编号 非空"
        assert row[3], "原文句 非空"
        assert row[4], "条款ID 非空"
    # 拒判清单页原因非空
    for row in data[SHEET_REJECTS][1:]:
        assert row[3], "原因 非空"


# -- 表头冻结 + 数值右对齐 + 换行 -------------------------------------------


def test_header_frozen_all_sheets(tmp_path):
    """表头冻结（freeze_panes=A2）。"""

    pf, ed, rr = _sample_data()
    out = tmp_path / "analysis.xlsx"
    export_pattern_analysis_xlsx(out, pf, ed, rr)
    wb = load_workbook(out)
    for sheet in SHEETS:
        assert wb[sheet].freeze_panes == "A2", f"{sheet} 表头未冻结"


def test_numeric_right_aligned_and_wrap(tmp_path):
    """数值列右对齐 + 长文本换行。"""

    pf, ed, rr = _sample_data()
    out = tmp_path / "analysis.xlsx"
    export_pattern_analysis_xlsx(out, pf, ed, rr)
    wb = load_workbook(out)
    # 模式族页事件数列（第 3 列）右对齐
    ws = wb[SHEET_PATTERNS]
    assert ws.cell(row=2, column=3).alignment.horizontal == "right"
    # 证据明细页原文句列（第 4 列）换行
    ws2 = wb[SHEET_EVIDENCE]
    assert ws2.cell(row=2, column=4).alignment.wrap_text is True
    # 表头加粗
    assert ws.cell(row=1, column=1).font.bold is True


def test_column_widths_set(tmp_path):
    """列宽已设（非默认）。"""

    pf, ed, rr = _sample_data()
    out = tmp_path / "analysis.xlsx"
    export_pattern_analysis_xlsx(out, pf, ed, rr)
    wb = load_workbook(out)
    ws = wb[SHEET_EVIDENCE]
    # 原文句列宽 50（长文本）
    assert ws.column_dimensions["D"].width == 50


# -- 待确认族进拒判清单页并写明候选条款 ------------------------------------


def test_pending_confirmation_in_reject_sheet(tmp_path):
    """「待确认」族进拒判清单页并写明候选条款。"""

    pf, ed, rr = _sample_data()
    out = tmp_path / "analysis.xlsx"
    export_pattern_analysis_xlsx(out, pf, ed, rr)
    data = read_back(out)
    reject_rows = data[SHEET_REJECTS][1:]  # 跳表头

    pending = [r for r in reject_rows if r[0] == "待确认族"]
    assert len(pending) == 1, "待确认族进拒判清单页"
    assert "候选" in pending[0][4] or "R7" in pending[0][4], "待确认族写明候选条款"
    assert pending[0][2] == "PAT-NOBASIS-001", "带族 id"

    rejected = [r for r in reject_rows if r[0] == "拒判事件"]
    assert len(rejected) == 1, "拒判事件进拒判清单页"
    assert "住院级别" in rejected[0][3], "拒判原因写明缺什么"


# -- 条款依据页覆盖 R1–R10 --------------------------------------------------


def test_clause_sheet_covers_r1_r10(tmp_path):
    """条款依据页默认覆盖 R1–R10 条款底表（依据文件/文号/条款/摘录）。"""

    pf, ed, rr = _sample_data()
    out = tmp_path / "analysis.xlsx"
    export_pattern_analysis_xlsx(out, pf, ed, rr)  # clause_rows 默认
    data = read_back(out)
    clause_rows = data[SHEET_CLAUSES][1:]
    rule_ids = {r[0] for r in clause_rows}
    assert rule_ids == set(RULES), "条款依据页覆盖 R1–R10"
    # 关键列（依据文件/文号/原文摘录）非空
    for r in clause_rows:
        assert r[1], "依据文件非空"
        assert r[2], "文号非空"
        assert r[4], "原文摘录非空"


def test_default_clause_rows_from_rule_table():
    rows = default_clause_rows()
    assert {r.rule_id for r in rows} == set(RULES)
    for r in rows:
        rule = RULES[r.rule_id]
        assert r.basis_file == rule.basis_file
        assert r.doc_number == rule.doc_number
        assert r.excerpt == rule.excerpt


def test_custom_clause_rows(tmp_path):
    """条款依据页可传自定义 clause_rows。"""

    pf, ed, rr = _sample_data()
    custom = [ClauseBasisRow("R1", "file.html", "文号", "条款", "摘录")]
    out = tmp_path / "analysis.xlsx"
    export_pattern_analysis_xlsx(out, pf, ed, rr, clause_rows=custom)
    data = read_back(out)
    assert len(data[SHEET_CLAUSES]) - 1 == 1
    assert data[SHEET_CLAUSES][1][0] == "R1"


# -- 证据明细页列齐备 --------------------------------------------------------


def test_evidence_detail_columns(tmp_path):
    pf, ed, rr = _sample_data()
    out = tmp_path / "analysis.xlsx"
    export_pattern_analysis_xlsx(out, pf, ed, rr)
    data = read_back(out)
    header = data[SHEET_EVIDENCE][0]
    assert header == ["事件编号", "科室", "原文行号", "原文句", "条款ID"]
    # 行数 == 证据明细数
    assert len(data[SHEET_EVIDENCE]) - 1 == len(ed)


def test_empty_pattern_families_still_writes_sheets(tmp_path):
    """空模式族（仅拒判清单）仍写四页签（不崩）。"""

    out = tmp_path / "empty.xlsx"
    export_pattern_analysis_xlsx(out, [], [], _sample_data()[2])
    data = read_back(out)
    assert set(data.keys()) == set(SHEETS)
    assert len(data[SHEET_PATTERNS]) == 1  # 仅表头
