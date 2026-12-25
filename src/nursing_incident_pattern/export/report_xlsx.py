"""导出《护理不良事件模式分析表》xlsx（四页签）（M10 · Task 48）。

导出护理部现场要用的 xlsx，**四页签**：

1. **模式族**页：族 id、名称、事件数、涉及科室、条款、状态；
2. **证据明细**页：事件编号、科室、原文行号、原文句、条款 ID；
3. **条款依据**页：条款 ID、依据文件、文号、条款、原文摘录（默认 R1–R10
   条款底表全量）；
4. **拒判清单**页：拒判事件、拒判原因、待补什么——**「待确认」族也进本页
   并写明候选条款**（匹配不到 R1–R9 的族不自动定性，交人工判读）。

样式：**表头冻结**（freeze_panes）、**列宽**、长文本**换行**、数值列
**右对齐**。导出行数与模式族数一致；文件可被再次打开校验
（openpyxl `load_workbook` 回读关键列非空）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from ..rules import RULES

#: 四页签名（院内口语）。
SHEET_PATTERNS = "模式族"
SHEET_EVIDENCE = "证据明细"
SHEET_CLAUSES = "条款依据"
SHEET_REJECTS = "拒判清单"
SHEETS: tuple[str, ...] = (SHEET_PATTERNS, SHEET_EVIDENCE, SHEET_CLAUSES, SHEET_REJECTS)

#: 拒判清单页两类条目。
KIND_REJECTED_EVENT = "rejected_event"  # 拒判事件
KIND_PENDING_CONFIRMATION = "pending_confirmation"  # 待确认族（写明候选条款）


@dataclass(frozen=True)
class PatternFamilyRow:
    """模式族页一行。"""

    pattern_id: str
    name: str
    event_count: int
    involved_departments: tuple[str, ...]
    rule_refs: tuple[str, ...]  # 条款
    status: str  # draft/pending_review/confirmed/rejected/pending_info/...


@dataclass(frozen=True)
class EvidenceDetailRow:
    """证据明细页一行。"""

    incident_no: str
    dept_code: str
    source_line: int
    evidence_sentence: str  # 原文句（脱敏后文本，逐字不改写）
    rule_id: str  # 条款 ID


@dataclass(frozen=True)
class ClauseBasisRow:
    """条款依据页一行。"""

    rule_id: str
    basis_file: str
    doc_number: str
    clause: str
    excerpt: str


@dataclass(frozen=True)
class RejectListRow:
    """拒判清单页一行（拒判事件 或 待确认族）。"""

    kind: str  # rejected_event | pending_confirmation
    reason: str  # 拒判原因 / 待确认原因
    pending_or_candidates: str  # 待补什么 / 候选条款
    incident_no: str = ""  # 拒判事件编号
    pattern_id: str = ""  # 待确认族 id


def default_clause_rows() -> list[ClauseBasisRow]:
    """条款依据页默认内容：R1–R10 条款底表全量（依据文件/文号/条款/摘录）。"""

    return [
        ClauseBasisRow(
            rule_id=rule_id,
            basis_file=rule.basis_file,
            doc_number=rule.doc_number,
            clause=rule.clause,
            excerpt=rule.excerpt,
        )
        for rule_id, rule in sorted(RULES.items())
    ]


def _style_sheet(
    ws: Worksheet,
    numeric_cols: Sequence[int] = (),
    wrap_cols: Sequence[int] = (),
    widths: Sequence[int] | None = None,
) -> None:
    """表头冻结 + 加粗底色 + 列宽 + 长文本换行 + 数值右对齐。"""

    # 表头冻结（首行固定）
    ws.freeze_panes = "A2"
    # 表头样式（加粗 + 底色）
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="E8E8E8")
        cell.alignment = Alignment(horizontal="center", vertical="center")
    # 列宽
    for col_idx in range(1, ws.max_column + 1):
        letter = get_column_letter(col_idx)
        ws.column_dimensions[letter].width = (widths[col_idx - 1] if widths else 18)
    # 数据行：换行 + 数值右对齐
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            if cell.column in wrap_cols:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            elif cell.column in numeric_cols:
                cell.alignment = Alignment(horizontal="right", vertical="top")


def export_pattern_analysis_xlsx(
    output_path: str | Path,
    pattern_families: Sequence[PatternFamilyRow],
    evidence_details: Sequence[EvidenceDetailRow],
    reject_rows: Sequence[RejectListRow],
    clause_rows: Sequence[ClauseBasisRow] | None = None,
) -> Path:
    """导出四页签《护理不良事件模式分析表》xlsx。

    返回导出路径。**模式族页行数 == 模式族数**；拒判清单页含拒判事件与
    待确认族（写明候选条款）。
    """

    if clause_rows is None:
        clause_rows = default_clause_rows()

    wb = Workbook()

    # 页签 1：模式族
    ws = wb.active
    ws.title = SHEET_PATTERNS
    ws.append(["模式族ID", "族名", "事件数", "涉及科室", "条款", "状态"])
    for row in pattern_families:
        ws.append(
            [
                row.pattern_id,
                row.name,
                row.event_count,
                "、".join(row.involved_departments),
                "、".join(row.rule_refs),
                row.status,
            ]
        )
    _style_sheet(ws, numeric_cols=(3,), wrap_cols=(4, 5), widths=(16, 24, 10, 24, 16, 16))

    # 页签 2：证据明细
    ws2 = wb.create_sheet(SHEET_EVIDENCE)
    ws2.append(["事件编号", "科室", "原文行号", "原文句", "条款ID"])
    for row in evidence_details:
        ws2.append(
            [row.incident_no, row.dept_code, row.source_line, row.evidence_sentence, row.rule_id]
        )
    _style_sheet(ws2, numeric_cols=(3,), wrap_cols=(4,), widths=(14, 14, 10, 50, 10))

    # 页签 3：条款依据
    ws3 = wb.create_sheet(SHEET_CLAUSES)
    ws3.append(["条款ID", "依据文件", "文号", "条款", "原文摘录"])
    for row in clause_rows:
        ws3.append([row.rule_id, row.basis_file, row.doc_number, row.clause, row.excerpt])
    _style_sheet(ws3, numeric_cols=(), wrap_cols=(2, 4, 5), widths=(10, 40, 22, 16, 50))

    # 页签 4：拒判清单（拒判事件 + 待确认族写明候选条款）
    ws4 = wb.create_sheet(SHEET_REJECTS)
    ws4.append(["类型", "事件编号", "模式族ID", "原因", "待补什么/候选条款"])
    for row in reject_rows:
        kind_label = "拒判事件" if row.kind == KIND_REJECTED_EVENT else "待确认族"
        ws4.append(
            [kind_label, row.incident_no, row.pattern_id, row.reason, row.pending_or_candidates]
        )
    _style_sheet(ws4, numeric_cols=(), wrap_cols=(4, 5), widths=(12, 14, 16, 40, 40))

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)
    return output_path


def read_back(path: str | Path) -> dict[str, list[list]]:
    """再次打开校验：回读四页签为 {sheet: rows}（关键列非空断言用）。"""

    wb = load_workbook(str(path))
    result: dict[str, list[list]] = {}
    for sheet in SHEETS:
        ws = wb[sheet]
        result[sheet] = [list(row) for row in ws.iter_rows(values_only=True)]
    return result
