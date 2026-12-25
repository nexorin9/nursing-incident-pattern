"""人工复核动作账验收（Task 12 · M6/M7）。

覆盖：四类复核动作（确认/改判/退回补录/更正记录）+ 流程动作、理由必填
校验、非法跃迁的明确提示（账本不记被拒动作）、账本只增不改、更正记录
保留原记录、审计与动作账条数一致。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.review import CorrectionRecord, ReviewAction, ReviewEntry, ReviewLedger
from nursing_incident_pattern.state import IllegalTransitionError, PatternState, PatternStateMachine


def _ledger_with(pattern_id: str = "P001") -> tuple[ReviewLedger, PatternStateMachine]:
    sm = PatternStateMachine()
    sm.create(pattern_id)
    return ReviewLedger(sm), sm


# -- 四类复核动作 ------------------------------------------------------------


def test_confirm_action_flow():
    ledger, sm = _ledger_with()
    ledger.submit_for_review("P001", actor="护理部安全管理员")
    entry = ledger.confirm("P001", actor="护理部主任", reason="季度审定通过")
    assert sm.state_of("P001") is PatternState.CONFIRMED
    assert entry.action == ReviewAction.CONFIRM.value
    assert entry.from_state == "pending_review" and entry.to_state == "confirmed"
    assert entry.actor == "护理部主任"


def test_reject_requires_reason():
    ledger, sm = _ledger_with("P002")
    ledger.submit_for_review("P002", actor="管理员")
    with pytest.raises(ValueError):
        ledger.reject("P002", actor="护士长", reason="  ")
    entry = ledger.reject("P002", actor="护士长", reason="经核对属设备报修，非护理不良事件")
    assert sm.state_of("P002") is PatternState.REJECTED
    assert entry.reason


def test_return_for_info_requires_what_is_missing():
    """退回补录必须写明缺什么（理由必填）。"""

    ledger, sm = _ledger_with("P003")
    ledger.submit_for_review("P003", actor="管理员")
    with pytest.raises(ValueError):
        ledger.return_for_info("P003", actor="护士长", reason="")
    entry = ledger.return_for_info("P003", actor="护士长", reason="缺原文行号锚点，请补录证据行")
    assert sm.state_of("P003") is PatternState.PENDING_INFO
    assert "行号" in entry.reason


def test_correction_record_keeps_original():
    """已写回的族被改判：新增更正记录，原记录保留（只增不改）。"""

    ledger, sm = _ledger_with("P004")
    ledger.submit_for_review("P004", actor="管理员")
    ledger.confirm("P004", actor="主任")
    # 模拟写回成功后的快照（Task 38 的写回账会带回执号）
    original = {"pattern_id": "P004", "name": "交接班记录缺失", "state": "confirmed", "receipt_no": "WB-2026Q1-001"}
    ledger.record_correction(
        "P004",
        original_snapshot=original,
        corrected_snapshot={"pattern_id": "P004", "name": "交接班记录缺失（改判：并入危急值族）", "state": "pending_review"},
        actor="护理部主任",
        reason="季度审定会上改判到 R7 族",
    )
    assert len(ledger.corrections) == 1
    record = ledger.corrections[0]
    assert isinstance(record, CorrectionRecord)
    assert record.original_snapshot["receipt_no"] == "WB-2026Q1-001", "原记录（含回执号）保留"
    assert record.corrected_snapshot["state"] == "pending_review"
    # 更正后族可重开复核
    ledger.reopen("P004", actor="护理部主任", reason="改判到 R7 族")
    assert sm.state_of("P004") is PatternState.PENDING_REVIEW
    assert len(ledger.corrections) == 1, "重开不再新增更正记录"


def test_correction_requires_reason_and_blocks_model():
    ledger, _sm = _ledger_with("P005")
    with pytest.raises(ValueError):
        ledger.record_correction("P005", {}, {}, actor="主任", reason="")
    with pytest.raises(IllegalTransitionError):
        ledger.record_correction("P005", {}, {}, actor="model:x", reason="模型想改")


# -- 非法动作的明确提示（不静默失败）----------------------------------------


def test_illegal_action_raises_and_ledger_not_written():
    ledger, sm = _ledger_with("P006")
    # draft 直接 confirm → 状态机拒（IllegalTransitionError），账本不记
    with pytest.raises(IllegalTransitionError):
        ledger.confirm("P006", actor="主任")
    assert ledger.entries == (), "被拒动作不得进人工动作账"
    assert sm.state_of("P006") is PatternState.DRAFT


def test_model_cannot_perform_review_actions():
    ledger, sm = _ledger_with("P007")
    with pytest.raises(IllegalTransitionError):
        ledger.confirm("P007", actor="model:gateway", reason="x")
    assert sm.state_of("P007") is PatternState.DRAFT
    assert ledger.entries == ()


# -- 账本只增不改与条数一致 --------------------------------------------------


def test_ledger_is_append_only_and_counts_match():
    ledger, sm = _ledger_with("P008")
    ledger.submit_for_review("P008", actor="管理员")
    ledger.confirm("P008", actor="主任")
    ledger.archive("P008", actor="主任")
    entries_snapshot = ledger.entries
    assert len(entries_snapshot) == 3
    # 没有删除/修改/清空接口
    assert not hasattr(ledger, "delete_entry")
    assert not hasattr(ledger, "clear")
    # 再读一遍，历史不变
    assert ledger.entries == entries_snapshot
    # 人工动作账条数 == 状态机接受的人工跃迁条数（create 除外）
    accepted_human = [
        entry for entry in sm.audit
        if entry.outcome == "accepted" and entry.action != "create" and not entry.actor.startswith(("model", "system"))
    ]
    assert len(accepted_human) == len(ledger.entries)


def test_entry_fields_complete():
    ledger, _sm = _ledger_with("P009")
    ledger.submit_for_review("P009", actor="管理员", reason="季度建索引完成")
    entry = ledger.entries[0]
    assert isinstance(entry, ReviewEntry)
    assert entry.entry_id == 1
    assert entry.timestamp
    assert entry.pattern_id == "P009"
    assert entry.actor == "管理员"
    assert entry.reason == "季度建索引完成"


def test_system_actions_recorded_separately():
    """写回失败的系统动作进账本但 actor 标明 system:writeback。"""

    ledger, sm = _ledger_with("P010")
    ledger.submit_for_review("P010", actor="管理员")
    ledger.confirm("P010", actor="主任")
    ledger.mark_writeback_failed("P010", reason="对端 5xx 退避超次")
    assert sm.state_of("P010") is PatternState.WRITEBACK_FAILED
    entry = ledger.entries[-1]
    assert entry.action == "mark_writeback_failed"
    assert entry.actor == "system:writeback"
