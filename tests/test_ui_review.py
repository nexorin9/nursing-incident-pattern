"""复核界面验收（Task 46 · 核心差异化 M7）。

覆盖：**四类动作**（确认/改判不成立/退回补录/更正记录）、**必填理由校验**
（改判/退回/更正理由缺失给明确提示）、**非法跃迁明确提示**（不静默失败）、
**更正记录只增不改**（已写回族被改判新增记录、原记录保留）、**人工动作账
条数与成功操作次数一致**、模型通道被封锁（状态只由人工动作推进）、界面
不直接改状态字段（动作只经 ReviewLedger + 状态机）、复核面板 UI offscreen
渲染与按钮入口。
"""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6", reason="复核界面验收需要 PySide6")

from nursing_incident_pattern.review import ReviewLedger
from nursing_incident_pattern.state import PatternState, PatternStateMachine
from nursing_incident_pattern.ui.review_panel import (
    ReviewPanel,
    ReviewPanelWidget,
)

ACTOR = "护理部主任"
NURSE = "护士长"


def _setup() -> tuple[PatternStateMachine, ReviewLedger, ReviewPanel]:
    sm = PatternStateMachine()
    ledger = ReviewLedger(sm)
    panel = ReviewPanel(ledger, sm)
    return sm, ledger, panel


def _make_pattern(sm, ledger, panel, pattern_id: str, target: str) -> None:
    """建模式族并推到目标态（draft/pending_review/confirmed/rejected）。"""

    sm.create(pattern_id, actor="system:ingest")
    if target == "draft":
        return
    ledger.submit_for_review(pattern_id, actor=ACTOR)  # draft → pending_review
    if target == "pending_review":
        return
    if target == "confirmed":
        ledger.confirm(pattern_id, actor=ACTOR)  # pending_review → confirmed
        return
    if target == "rejected":
        ledger.reject(pattern_id, actor=ACTOR, reason="证据不足")  # → rejected


# -- 四类动作 ----------------------------------------------------------------


def test_confirm_action():
    """确认：pending_review → confirmed，落人工动作账。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "pending_review")
    result = panel.confirm("P1", ACTOR)
    assert result.success is True
    assert result.entry is not None
    assert result.entry.action == "confirm"
    assert result.entry.from_state == "pending_review"
    assert result.entry.to_state == "confirmed"
    assert sm.state_of("P1") == PatternState.CONFIRMED


def test_reject_action_requires_reason():
    """改判不成立：理由必填，缺失给明确提示（不落账）。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "pending_review")
    before = len(ledger.entries)
    result = panel.reject("P1", ACTOR, "")  # 空理由
    assert result.success is False
    assert "理由" in result.message
    assert len(ledger.entries) == before, "校验失败不落账"
    assert sm.state_of("P1") == PatternState.PENDING_REVIEW, "状态未推进"


def test_reject_action():
    """改判不成立（带理由）：pending_review → rejected。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "pending_review")
    result = panel.reject("P1", ACTOR, "经核对该族不成立，实为偶发")
    assert result.success is True
    assert result.entry.action == "reject"
    assert result.entry.to_state == "rejected"
    assert sm.state_of("P1") == PatternState.REJECTED


def test_return_for_info_action():
    """退回补录（带理由，写明缺什么）：pending_review → pending_info。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "pending_review")
    result = panel.return_for_info("P1", NURSE, "缺抢救时间戳字段，待补录")
    assert result.success is True
    assert result.entry.action == "return_for_info"
    assert result.entry.to_state == "pending_info"
    assert sm.state_of("P1") == PatternState.PENDING_INFO


def test_return_for_info_requires_reason():
    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "pending_review")
    result = panel.return_for_info("P1", NURSE, "   ")
    assert result.success is False
    assert "理由" in result.message


def test_correct_action_on_written_back():
    """更正记录：已写回（confirmed）的族被改判 → 新增更正记录。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "confirmed")
    result = panel.correct(
        "P1", ACTOR, "改判到 R4 族", original_snapshot={"state": "confirmed"},
        corrected_snapshot={"state": "pending_review", "new_family": "R4"},
    )
    assert result.success is True
    assert result.correction is not None
    assert result.correction.pattern_id == "P1"
    assert len(ledger.corrections) == 1


def test_correct_requires_reason():
    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "confirmed")
    result = panel.correct("P1", ACTOR, "", {}, {})
    assert result.success is False
    assert "理由" in result.message


def test_correct_only_for_written_back():
    """更正记录仅对已写回的族（draft/pending_review 不可更正）。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "pending_review")
    result = panel.correct("P1", ACTOR, "改判", {}, {})
    assert result.success is False
    assert "已写回" in result.message or "未写回" in result.message
    assert len(ledger.corrections) == 0


# -- 更正记录只增不改 --------------------------------------------------------


def test_correction_append_only():
    """已写回族被改判多次 → 每次新增更正记录，原记录保留（只增不改）。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "confirmed")
    panel.correct("P1", ACTOR, "第一次改判", {"v": 1}, {"v": 2})
    panel.correct("P1", ACTOR, "第二次改判", {"v": 2}, {"v": 3})
    corrections = ledger.corrections
    assert len(corrections) == 2, "两次更正各落一条"
    # 原记录保留（只增不改）：第一条快照不变
    assert corrections[0].original_snapshot == {"v": 1}
    assert corrections[0].corrected_snapshot == {"v": 2}
    assert corrections[1].original_snapshot == {"v": 2}
    # correction_id 递增
    assert corrections[0].correction_id == 1
    assert corrections[1].correction_id == 2


# -- 非法跃迁明确提示（不静默）----------------------------------------------


def test_illegal_transition_explicit_message():
    """非法跃迁（draft 直接 confirm）→ 明确提示，不静默失败、状态不推进。"""

    sm, ledger, panel = _setup()
    sm.create("P1", actor="system:ingest")  # draft
    before = len(ledger.entries)
    result = panel.confirm("P1", ACTOR)  # draft → confirmed 非法
    assert result.success is False
    assert "非法" in result.message or "illegal" in result.message.lower()
    assert len(ledger.entries) == before, "非法跃迁不落账"
    assert sm.state_of("P1") == PatternState.DRAFT, "状态未推进"


def test_illegal_reject_on_draft():
    """draft 态 reject 非法（reject 须 pending_review）→ 明确提示。"""

    sm, ledger, panel = _setup()
    sm.create("P1", actor="system:ingest")
    result = panel.reject("P1", ACTOR, "理由")
    assert result.success is False
    assert sm.state_of("P1") == PatternState.DRAFT


# -- 模型通道封锁（状态只由人工动作推进）------------------------------------


def test_model_actor_blocked():
    """模型 actor（model:*）执行复核动作被封锁 → 明确提示，状态不推进。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "pending_review")
    result = panel.confirm("P1", "model:gateway")  # 模型通道
    assert result.success is False
    assert "模型" in result.message or "model" in result.message.lower()
    assert sm.state_of("P1") == PatternState.PENDING_REVIEW, "模型不得推进状态"


def test_interface_does_not_modify_state_directly():
    """动作只经 ReviewLedger + 状态机推进（界面不直接改状态字段）。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "pending_review")
    # 经面板 confirm → 状态机推进（非直接改字段）
    panel.confirm("P1", ACTOR)
    assert sm.state_of("P1") == PatternState.CONFIRMED
    # 账本记录了这次推进（谁/何时/从哪态到哪态/理由）
    entry = ledger.entries[-1]
    assert entry.actor == ACTOR
    assert entry.from_state == "pending_review"
    assert entry.to_state == "confirmed"
    assert entry.timestamp  # 何时


# -- 人工动作账条数与操作次数一致 --------------------------------------------


def test_ledger_count_matches_successful_operations():
    """账本条数 = 成功推进次数（校验失败/非法跃迁不落账）。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "pending_review")  # create + submit = 2 账
    base = len(ledger.entries)

    # 成功操作 1：confirm
    panel.confirm("P1", ACTOR)
    assert len(ledger.entries) == base + 1

    # 非法操作：confirm 已 confirmed 的族（confirmed → confirmed 非法）→ 不落账
    panel.confirm("P1", ACTOR)
    assert len(ledger.entries) == base + 1, "非法跃迁不落账"

    # 校验失败：reject 空理由 → 不落账
    _make_pattern(sm, ledger, panel, "P2", "pending_review")
    base2 = len(ledger.entries)
    panel.reject("P2", ACTOR, "")  # 空理由，校验失败
    assert len(ledger.entries) == base2, "校验失败不落账"
    # 成功 reject → 落账
    panel.reject("P2", ACTOR, "不成立")
    assert len(ledger.entries) == base2 + 1


def test_correction_not_in_action_ledger():
    """更正记录落 corrections 账（独立于人工动作账 entries）。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "confirmed")
    before_entries = len(ledger.entries)
    panel.correct("P1", ACTOR, "改判", {}, {})
    assert len(ledger.entries) == before_entries, "更正不推进状态、不落动作账"
    assert len(ledger.corrections) == 1


# -- 复核面板 UI（offscreen）------------------------------------------------


def test_review_panel_widget_actions(qapp):
    """面板 UI：四按钮入口 + 理由输入 + 明确提示标签。"""

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P1", "pending_review")
    widget = ReviewPanelWidget(panel, "P1", ACTOR)

    # 改判不成立（空理由）→ 明确提示
    widget.set_reason("")
    widget._reject_button.click()
    assert "理由" in widget.message_text()

    # 改判不成立（带理由）→ 成功提示
    widget.set_reason("实为偶发，不成立")
    widget._reject_button.click()
    assert "成功" in widget.message_text() or "rejected" in widget.message_text()
    assert sm.state_of("P1") == PatternState.REJECTED


def test_review_panel_widget_renders(qapp):
    """面板 UI 渲染：理由输入 + 四动作按钮齐备（offscreen 不崩）。"""

    from PySide6.QtWidgets import QLineEdit

    sm, ledger, panel = _setup()
    _make_pattern(sm, ledger, panel, "P-XYZ", "pending_review")
    widget = ReviewPanelWidget(panel, "P-XYZ", ACTOR)
    assert widget.findChild(QLineEdit) is not None, "缺理由输入框"
    assert widget._confirm_button is not None
    assert widget._reject_button is not None
    assert widget._return_button is not None
    assert widget._correct_button is not None
    assert widget.message_text() == ""
