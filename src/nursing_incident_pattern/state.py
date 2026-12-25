"""模式族状态机（M6 底座 · 闭环维度「业务状态生命周期」）。

状态机：`draft → pending_review → confirmed → archived`，分支
`rejected` / `pending_info` / `writeback_failed`（spec.md 第 4 节）。

三条硬纪律：

1. **状态只由人工动作推进**：每次跃迁必须带 `actor`（谁）+ `action`
   （哪个复核动作）+ `reason`（理由），落审计账。
2. **模型输出一律停在 `draft`**：`actor` 以 `model` 开头的任何跃迁请求
   直接被拒（`ModelAdvanceRejectedError`）并留审计——模型没有推进状态
   的通道（Task 44 的「不可达时状态不越过 draft」有专门断言）。
3. **非法跃迁被拒并写审计**：跃迁表之外的目标态抛
   `IllegalTransitionError`，被拒的尝试同样落审计（含尝试者、目标态、
   拒绝原因），不静默。

`writeback_failed` 分支由写回结果（系统动作，Task 38/39）触发，
actor 固定为 `system:writeback`——它不是人工动作，也不是模型动作。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from enum import Enum


class PatternState(str, Enum):
    """模式族状态。"""

    DRAFT = "draft"                          # 草稿（机器生成，含模型输出）
    PENDING_REVIEW = "pending_review"        # 待复核（护士长）
    CONFIRMED = "confirmed"                  # 已确认（护理部主任审定）
    ARCHIVED = "archived"                    # 已归档（季度结束）
    REJECTED = "rejected"                    # 改判不成立
    PENDING_INFO = "pending_info"            # 退回补录（证据不足）
    WRITEBACK_FAILED = "writeback_failed"    # 写回失败（退避超次）


#: 合法跃迁表（键=当前态，值=允许的目标态集合）。
LEGAL_TRANSITIONS: dict[PatternState, frozenset[PatternState]] = {
    PatternState.DRAFT: frozenset({PatternState.PENDING_REVIEW}),
    PatternState.PENDING_REVIEW: frozenset(
        {PatternState.CONFIRMED, PatternState.REJECTED, PatternState.PENDING_INFO}
    ),
    PatternState.PENDING_INFO: frozenset({PatternState.PENDING_REVIEW}),
    PatternState.REJECTED: frozenset({PatternState.PENDING_REVIEW}),
    PatternState.CONFIRMED: frozenset(
        {PatternState.ARCHIVED, PatternState.PENDING_REVIEW, PatternState.WRITEBACK_FAILED}
    ),
    PatternState.WRITEBACK_FAILED: frozenset({PatternState.CONFIRMED, PatternState.ARCHIVED}),
    PatternState.ARCHIVED: frozenset(),  # 终态
}

#: 复核动作 → 允许的目标态（人工动作与跃迁的绑定）。
ACTION_TARGETS: dict[str, frozenset[PatternState]] = {
    "submit_for_review": frozenset({PatternState.PENDING_REVIEW}),
    "confirm": frozenset({PatternState.CONFIRMED}),
    "reject": frozenset({PatternState.REJECTED}),
    "return_for_info": frozenset({PatternState.PENDING_INFO}),
    "resubmit": frozenset({PatternState.PENDING_REVIEW}),
    "reopen": frozenset({PatternState.PENDING_REVIEW}),
    "archive": frozenset({PatternState.ARCHIVED}),
}

#: 系统动作（写回结果触发，非人工非模型）。
SYSTEM_ACTIONS: dict[str, frozenset[PatternState]] = {
    "mark_writeback_failed": frozenset({PatternState.WRITEBACK_FAILED}),
    "resume_after_writeback": frozenset({PatternState.CONFIRMED}),
}


class StateMachineError(RuntimeError):
    """状态机错误基类。"""


class IllegalTransitionError(StateMachineError):
    """非法跃迁（被拒并写审计）。"""


class ModelAdvanceRejectedError(StateMachineError):
    """模型输出试图推进状态（被拒并写审计）——模型只能停在 draft。"""


@dataclass(frozen=True)
class AuditEntry:
    """一条状态审计（含被拒的尝试——失败也要留痕）。"""

    timestamp: str
    pattern_id: str
    from_state: str
    to_state: str
    actor: str
    action: str
    reason: str
    outcome: str  # accepted | rejected_illegal | rejected_model
    note: str = ""


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class PatternStateMachine:
    """模式族状态机：跃迁校验 + 审计账（只增不改）。"""

    def __init__(self) -> None:
        self._states: dict[str, PatternState] = {}
        self._audit: list[AuditEntry] = []

    # -- 创建与读取 ---------------------------------------------------------

    def create(self, pattern_id: str, actor: str = "system:ingest") -> PatternState:
        """新建模式族一律落 `draft`（机器/模型产出的唯一允许状态）。"""

        if pattern_id in self._states:
            raise StateMachineError(f"模式族已存在：{pattern_id}")
        self._states[pattern_id] = PatternState.DRAFT
        self._audit.append(
            AuditEntry(
                timestamp=_now(),
                pattern_id=pattern_id,
                from_state="—",
                to_state=PatternState.DRAFT.value,
                actor=actor,
                action="create",
                reason="新建模式族（机器产出一律停 draft）",
                outcome="accepted",
            )
        )
        return PatternState.DRAFT

    def state_of(self, pattern_id: str) -> PatternState:
        try:
            return self._states[pattern_id]
        except KeyError as exc:
            raise StateMachineError(f"未知模式族：{pattern_id}") from exc

    @property
    def audit(self) -> tuple[AuditEntry, ...]:
        """审计账只读视图（只增不改：没有删除/修改接口）。"""

        return tuple(self._audit)

    # -- 跃迁 ---------------------------------------------------------------

    def transition(
        self,
        pattern_id: str,
        to_state: PatternState | str,
        actor: str,
        action: str,
        reason: str,
    ) -> AuditEntry:
        """执行一次跃迁：校验 actor / 动作 / 跃迁表，落审计。

        * `actor` 以 `model` 开头 → `ModelAdvanceRejectedError`（模型无
          推进通道）；
        * `action` 不在动作表、或目标态与动作绑定不符、或跃迁表拒绝
          → `IllegalTransitionError`；
        * 被拒的尝试同样落审计（`outcome=rejected_*`）。
        """

        target = PatternState(to_state) if not isinstance(to_state, PatternState) else to_state
        current = self.state_of(pattern_id)

        # 1) 模型通道封锁
        if actor.startswith("model"):
            entry = AuditEntry(
                timestamp=_now(),
                pattern_id=pattern_id,
                from_state=current.value,
                to_state=target.value,
                actor=actor,
                action=action,
                reason=reason,
                outcome="rejected_model",
                note="模型输出不得推进状态（一律停 draft）",
            )
            self._audit.append(entry)
            raise ModelAdvanceRejectedError(
                f"模型输出试图把 {pattern_id} 从 {current.value} 推到 {target.value}：被拒"
            )

        # 2) 动作与目标态绑定校验
        allowed_by_action = ACTION_TARGETS.get(action) or SYSTEM_ACTIONS.get(action)
        if allowed_by_action is None:
            self._reject(pattern_id, current, target, actor, action, reason, "未知动作")
            raise IllegalTransitionError(f"未知复核动作：{action}")
        if target not in allowed_by_action:
            self._reject(pattern_id, current, target, actor, action, reason, "动作与目标态不符")
            raise IllegalTransitionError(
                f"动作 {action} 不允许推到 {target.value}（允许：{sorted(s.value for s in allowed_by_action)}）"
            )

        # 3) 跃迁表校验
        if target not in LEGAL_TRANSITIONS[current]:
            self._reject(pattern_id, current, target, actor, action, reason, "跃迁表拒绝")
            raise IllegalTransitionError(
                f"非法跃迁：{pattern_id} {current.value} → {target.value}"
            )

        # 4)  accepted：推进 + 审计
        self._states[pattern_id] = target
        entry = AuditEntry(
            timestamp=_now(),
            pattern_id=pattern_id,
            from_state=current.value,
            to_state=target.value,
            actor=actor,
            action=action,
            reason=reason,
            outcome="accepted",
        )
        self._audit.append(entry)
        return entry

    def model_output(self, pattern_id: str) -> PatternState:
        """模型输出路径的唯一入口：只能创建/读取 `draft`。

        任何「模型把状态往前推」的调用都走不通——本方法不接收目标态。
        """

        if pattern_id not in self._states:
            return self.create(pattern_id, actor="model:output")
        state = self.state_of(pattern_id)
        if state is not PatternState.DRAFT:
            raise ModelAdvanceRejectedError(
                f"模型输出遇到非 draft 状态 {state.value}：不推进、不改写（{pattern_id}）"
            )
        return state

    def _reject(self, pattern_id, current, target, actor, action, reason, note) -> None:
        self._audit.append(
            AuditEntry(
                timestamp=_now(),
                pattern_id=pattern_id,
                from_state=current.value if isinstance(current, PatternState) else str(current),
                to_state=target.value if isinstance(target, PatternState) else str(target),
                actor=actor,
                action=action,
                reason=reason,
                outcome="rejected_illegal",
                note=note,
            )
        )
