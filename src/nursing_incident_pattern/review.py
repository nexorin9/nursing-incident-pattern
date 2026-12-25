"""人工复核动作账 + 更正记录（M6/M7 · 闭环维度「确认回写」与「安全与审计」）。

复核动作（确认 / 改判 / 退回补录 / 更正记录）落**人工动作账**：谁在
何时把哪个模式族从哪态推到哪态 + 理由。账本**只增不改**——没有删除、
修改、清空接口；读视图返回不可变副本。

更正记录：已写回的族被改判时，**新增**一条更正记录（原记录保留），
写明改判前后的快照（族名 / 状态 / 写回回执号）与理由。这是「已写回
的被改判时写更正记录而非删原记录」的落地。

动作与状态机的绑定：每个复核动作经 `PatternStateMachine.transition`
执行（非法跃迁在那里被拒并留审计），本账本只记**被接受**的动作——
账本条数 = 成功推进次数的断言由此成立。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from enum import Enum

from .state import (
    ACTION_TARGETS,
    SYSTEM_ACTIONS,
    AuditEntry,
    IllegalTransitionError,
    PatternState,
    PatternStateMachine,
)


class ReviewAction(str, Enum):
    """四类复核动作（外加提交/再提交/重开/归档的流程动作）。"""

    SUBMIT = "submit_for_review"        # 提交复核：draft → pending_review
    CONFIRM = "confirm"                  # 确认：pending_review → confirmed
    REJECT = "reject"                    # 改判不成立：pending_review → rejected
    RETURN_FOR_INFO = "return_for_info"  # 退回补录：pending_review → pending_info
    RESUBMIT = "resubmit"                # 补录完成再提交：pending_info → pending_review
    REOPEN = "reopen"                    # 重开/改判到别族：rejected|confirmed → pending_review
    ARCHIVE = "archive"                  # 归档：confirmed → archived


@dataclass(frozen=True)
class ReviewEntry:
    """一条人工动作账。"""

    entry_id: int
    timestamp: str
    pattern_id: str
    action: str
    from_state: str
    to_state: str
    actor: str
    reason: str


@dataclass(frozen=True)
class CorrectionRecord:
    """一条更正记录（只增不改：原记录保留，新增本条）。"""

    correction_id: int
    timestamp: str
    pattern_id: str
    original_snapshot: dict = field(default_factory=dict)
    corrected_snapshot: dict = field(default_factory=dict)
    actor: str = ""
    reason: str = ""


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class ReviewLedger:
    """人工动作账 + 更正记录账本（只增不改）。"""

    def __init__(self, state_machine: PatternStateMachine) -> None:
        self._sm = state_machine
        self._entries: list[ReviewEntry] = []
        self._corrections: list[CorrectionRecord] = []

    # -- 复核动作（每个动作 = 状态机跃迁 + 账本留痕）-----------------------

    def submit_for_review(self, pattern_id: str, actor: str, reason: str = "") -> ReviewEntry:
        return self._do(pattern_id, ReviewAction.SUBMIT, actor, reason)

    def confirm(self, pattern_id: str, actor: str, reason: str = "") -> ReviewEntry:
        return self._do(pattern_id, ReviewAction.CONFIRM, actor, reason, reason_required=False)

    def reject(self, pattern_id: str, actor: str, reason: str) -> ReviewEntry:
        """改判不成立：理由必填（改判必须说得清为什么不成立）。"""

        return self._do(pattern_id, ReviewAction.REJECT, actor, reason, reason_required=True)

    def return_for_info(self, pattern_id: str, actor: str, reason: str) -> ReviewEntry:
        """退回补录：理由必填（写明缺什么证据）。"""

        return self._do(pattern_id, ReviewAction.RETURN_FOR_INFO, actor, reason, reason_required=True)

    def resubmit(self, pattern_id: str, actor: str, reason: str = "") -> ReviewEntry:
        return self._do(pattern_id, ReviewAction.RESUBMIT, actor, reason)

    def reopen(self, pattern_id: str, actor: str, reason: str) -> ReviewEntry:
        """重开/改判到别族：理由必填。"""

        return self._do(pattern_id, ReviewAction.REOPEN, actor, reason, reason_required=True)

    def archive(self, pattern_id: str, actor: str, reason: str = "") -> ReviewEntry:
        return self._do(pattern_id, ReviewAction.ARCHIVE, actor, reason)

    def _do(
        self,
        pattern_id: str,
        action: ReviewAction,
        actor: str,
        reason: str,
        reason_required: bool = False,
    ) -> ReviewEntry:
        if reason_required and not reason.strip():
            raise ValueError(f"复核动作 {action.value} 必须带理由（{pattern_id}）")
        if actor.startswith("model"):
            # 账本层同样封锁模型通道（状态机层已拒，这里双保险留痕一致）
            raise IllegalTransitionError(f"模型输出不得执行复核动作：{actor}")
        from_state = self._sm.state_of(pattern_id)
        # 目标态由动作绑定决定（状态机校验合法性）
        allowed = ACTION_TARGETS.get(action.value) or SYSTEM_ACTIONS.get(action.value)
        assert allowed is not None
        to_state = next(iter(allowed))
        self._sm.transition(pattern_id, to_state, actor=actor, action=action.value, reason=reason)
        entry = ReviewEntry(
            entry_id=len(self._entries) + 1,
            timestamp=_now(),
            pattern_id=pattern_id,
            action=action.value,
            from_state=from_state.value,
            to_state=to_state.value,
            actor=actor,
            reason=reason,
        )
        self._entries.append(entry)
        return entry

    # -- 写回失败的系统动作（Task 38/39 消费；非人工非模型）----------------

    def mark_writeback_failed(self, pattern_id: str, actor: str = "system:writeback", reason: str = "") -> ReviewEntry:
        return self._system_do(pattern_id, "mark_writeback_failed", actor, reason)

    def resume_after_writeback(self, pattern_id: str, actor: str = "system:writeback", reason: str = "") -> ReviewEntry:
        return self._system_do(pattern_id, "resume_after_writeback", actor, reason)

    def _system_do(self, pattern_id: str, action: str, actor: str, reason: str) -> ReviewEntry:
        from_state = self._sm.state_of(pattern_id)
        to_state = next(iter(SYSTEM_ACTIONS[action]))
        self._sm.transition(pattern_id, to_state, actor=actor, action=action, reason=reason)
        entry = ReviewEntry(
            entry_id=len(self._entries) + 1,
            timestamp=_now(),
            pattern_id=pattern_id,
            action=action,
            from_state=from_state.value,
            to_state=to_state.value,
            actor=actor,
            reason=reason,
        )
        self._entries.append(entry)
        return entry

    # -- 更正记录 -----------------------------------------------------------

    def record_correction(
        self,
        pattern_id: str,
        original_snapshot: dict,
        corrected_snapshot: dict,
        actor: str,
        reason: str,
    ) -> CorrectionRecord:
        """已写回的族被改判：新增更正记录，原记录保留（只增不改）。"""

        if not reason.strip():
            raise ValueError(f"更正记录必须带理由（{pattern_id}）")
        if actor.startswith("model"):
            raise IllegalTransitionError(f"模型输出不得写更正记录：{actor}")
        record = CorrectionRecord(
            correction_id=len(self._corrections) + 1,
            timestamp=_now(),
            pattern_id=pattern_id,
            original_snapshot=dict(original_snapshot),
            corrected_snapshot=dict(corrected_snapshot),
            actor=actor,
            reason=reason,
        )
        self._corrections.append(record)
        return record

    # -- 只读视图（只增不改：没有删除/修改/清空接口）-----------------------

    @property
    def entries(self) -> tuple[ReviewEntry, ...]:
        return tuple(self._entries)

    @property
    def corrections(self) -> tuple[CorrectionRecord, ...]:
        return tuple(self._corrections)

    def audit(self) -> tuple[AuditEntry, ...]:
        return self._sm.audit
