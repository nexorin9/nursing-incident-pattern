"""模式族状态机验收（Task 12 · M6 底座）。

覆盖：合法跃迁全路径、非法跃迁被拒并留审计、模型输出停在 draft
（actor 通道封锁 + model_output 唯一入口）、系统动作（写回失败分支）、
审计账只增不改。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.state import (
    ACTION_TARGETS,
    LEGAL_TRANSITIONS,
    IllegalTransitionError,
    ModelAdvanceRejectedError,
    PatternState,
    PatternStateMachine,
    StateMachineError,
)


def _sm_with(pattern_id: str = "P001") -> PatternStateMachine:
    sm = PatternStateMachine()
    sm.create(pattern_id)
    return sm


def _advance(sm: PatternStateMachine, pattern_id: str, action: str, to_state: PatternState, actor: str = "护士长甲", reason: str = "按季度流程") -> None:
    sm.transition(pattern_id, to_state, actor=actor, action=action, reason=reason)


# -- 合法跃迁 ----------------------------------------------------------------


def test_full_happy_path_draft_to_archived():
    sm = _sm_with()
    assert sm.state_of("P001") is PatternState.DRAFT
    _advance(sm, "P001", "submit_for_review", PatternState.PENDING_REVIEW)
    _advance(sm, "P001", "confirm", PatternState.CONFIRMED)
    _advance(sm, "P001", "archive", PatternState.ARCHIVED)
    assert sm.state_of("P001") is PatternState.ARCHIVED
    # 审计账：create + 3 次跃迁 = 4 条，全部 accepted
    assert len(sm.audit) == 4
    assert all(entry.outcome == "accepted" for entry in sm.audit)


def test_branch_paths_rejected_and_pending_info():
    sm = _sm_with("P002")
    _advance(sm, "P002", "submit_for_review", PatternState.PENDING_REVIEW)
    _advance(sm, "P002", "reject", PatternState.REJECTED, reason="经核对不成立")
    assert sm.state_of("P002") is PatternState.REJECTED
    _advance(sm, "P002", "reopen", PatternState.PENDING_REVIEW, reason="补证据后重开")
    _advance(sm, "P002", "return_for_info", PatternState.PENDING_INFO, reason="缺原文行号")
    _advance(sm, "P002", "resubmit", PatternState.PENDING_REVIEW, reason="已补录")
    _advance(sm, "P002", "confirm", PatternState.CONFIRMED)
    assert sm.state_of("P002") is PatternState.CONFIRMED


def test_writeback_failed_branch_is_system_action():
    sm = _sm_with("P003")
    _advance(sm, "P003", "submit_for_review", PatternState.PENDING_REVIEW)
    _advance(sm, "P003", "confirm", PatternState.CONFIRMED)
    sm.transition("P003", PatternState.WRITEBACK_FAILED, actor="system:writeback", action="mark_writeback_failed", reason="退避 3 次超次")
    assert sm.state_of("P003") is PatternState.WRITEBACK_FAILED
    sm.transition("P003", PatternState.CONFIRMED, actor="system:writeback", action="resume_after_writeback", reason="写回恢复")
    assert sm.state_of("P003") is PatternState.CONFIRMED


def test_archived_is_terminal():
    sm = _sm_with("P004")
    _advance(sm, "P004", "submit_for_review", PatternState.PENDING_REVIEW)
    _advance(sm, "P004", "confirm", PatternState.CONFIRMED)
    _advance(sm, "P004", "archive", PatternState.ARCHIVED)
    with pytest.raises(IllegalTransitionError):
        _advance(sm, "P004", "reopen", PatternState.PENDING_REVIEW)
    assert LEGAL_TRANSITIONS[PatternState.ARCHIVED] == frozenset()


# -- 非法跃迁被拒并留审计 ----------------------------------------------------


def test_illegal_transition_rejected_and_audited():
    sm = _sm_with("P005")
    # draft 直接 confirm（跳过 pending_review）→ 非法
    with pytest.raises(IllegalTransitionError):
        _advance(sm, "P005", "confirm", PatternState.CONFIRMED)
    assert sm.state_of("P005") is PatternState.DRAFT, "被拒后状态不变"
    rejected = [entry for entry in sm.audit if entry.outcome == "rejected_illegal"]
    assert len(rejected) == 1, "被拒的尝试必须留审计"
    assert rejected[0].pattern_id == "P005"
    assert rejected[0].note


def test_action_target_mismatch_rejected():
    sm = _sm_with("P006")
    _advance(sm, "P006", "submit_for_review", PatternState.PENDING_REVIEW)
    # confirm 动作不允许推到 rejected
    with pytest.raises(IllegalTransitionError):
        sm.transition("P006", PatternState.REJECTED, actor="护士长甲", action="confirm", reason="x")
    assert sm.state_of("P006") is PatternState.PENDING_REVIEW


def test_unknown_action_rejected():
    sm = _sm_with("P007")
    with pytest.raises(IllegalTransitionError):
        sm.transition("P007", PatternState.CONFIRMED, actor="护士长甲", action="make_it_so", reason="x")


def test_unknown_pattern_raises():
    sm = PatternStateMachine()
    with pytest.raises(StateMachineError):
        sm.state_of("NOPE")


def test_duplicate_create_raises():
    sm = _sm_with("P008")
    with pytest.raises(StateMachineError):
        sm.create("P008")


# -- 模型输出停在 draft ------------------------------------------------------


def test_model_actor_cannot_transition():
    sm = _sm_with("P009")
    with pytest.raises(ModelAdvanceRejectedError):
        sm.transition("P009", PatternState.PENDING_REVIEW, actor="model:gateway", action="submit_for_review", reason="模型想推进")
    assert sm.state_of("P009") is PatternState.DRAFT
    rejected_model = [entry for entry in sm.audit if entry.outcome == "rejected_model"]
    assert len(rejected_model) == 1, "模型推进被拒也要留审计"


def test_model_output_only_creates_or_reads_draft():
    sm = PatternStateMachine()
    # 模型产出的唯一入口：创建即 draft
    assert sm.model_output("P010") is PatternState.DRAFT
    # 已是 draft → 可读
    assert sm.model_output("P010") is PatternState.DRAFT
    # 人工推进后，模型再「输出」遇到非 draft → 拒绝（不推进、不改写）
    _advance(sm, "P010", "submit_for_review", PatternState.PENDING_REVIEW)
    with pytest.raises(ModelAdvanceRejectedError):
        sm.model_output("P010")
    assert sm.state_of("P010") is PatternState.PENDING_REVIEW


def test_model_cannot_create_then_force_advance():
    """模型创建 draft 后，任何 actor=model* 的跃迁都被拒。"""

    sm = PatternStateMachine()
    sm.model_output("P011")
    for target in PatternState:
        if target is PatternState.DRAFT:
            continue
        with pytest.raises(ModelAdvanceRejectedError):
            sm.transition("P011", target, actor="model:extract", action="confirm", reason="x")
    assert sm.state_of("P011") is PatternState.DRAFT


# -- 审计账只增不改 ----------------------------------------------------------


def test_audit_ledger_is_append_only():
    sm = _sm_with("P012")
    _advance(sm, "P012", "submit_for_review", PatternState.PENDING_REVIEW)
    snapshot = list(sm.audit)
    _advance(sm, "P012", "confirm", PatternState.CONFIRMED)
    assert len(sm.audit) == len(snapshot) + 1
    assert sm.audit[: len(snapshot)] == tuple(snapshot), "历史审计条目不得被改写"
    # 没有删除/修改接口
    assert not hasattr(sm, "delete_audit") and not hasattr(sm, "clear_audit")


def test_action_targets_cover_all_human_actions():
    """动作表与跃迁表一致：每个人工动作的目标态都在跃迁表允许范围内。"""

    for action, targets in ACTION_TARGETS.items():
        for target in targets:
            # 存在某个源态允许该动作的目标即可（不要求所有源态）
            assert any(target in allowed for allowed in LEGAL_TRANSITIONS.values()), action
