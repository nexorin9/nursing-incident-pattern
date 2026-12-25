"""复核界面：确认 / 改判 / 退回补录 / 更正记录（M7 · Task 46）。

护士长与护理部主任的复核界面入口。**状态只由人工动作推进**——四种动作
都经 `ReviewLedger`（Task 12，绑定 `PatternStateMachine.transition` + 人工
动作账）执行，**界面不允许直接改状态字段**；非法跃迁给出**明确提示而非
静默失败**（`IllegalTransitionError` → 带原因的消息）。

四种动作：

* **确认（confirm）**：pending_review → confirmed（理由可选）；
* **改判不成立（reject）**：pending_review → rejected（**理由必填**，改判
  必须说得清为什么不成立）；
* **退回补录（return_for_info）**：pending_review → pending_info（**理由
  必填**，进待补证据并写明缺什么）；
* **更正记录（correct）**：已写回的族被改判时**新增**一条更正记录（原记录
  保留，只增不改；**理由必填** + 仅对已写回族）。

每个动作落人工动作账（谁、何时、从哪态到哪态、理由）——`ReviewLedger`
只记被接受的动作，**账本条数 = 成功推进次数**（测试断言）。

`ReviewPanel` 是可测逻辑核心；`ReviewPanelWidget`（QWidget）是界面入口
（四按钮 + 理由输入 + 明确提示标签）。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..review import CorrectionRecord, ReviewEntry, ReviewLedger
from ..state import IllegalTransitionError, PatternState, PatternStateMachine

#: 「已写回」状态集（更正记录只对这些族）。
_WRITTEN_BACK_STATES = frozenset(
    {PatternState.CONFIRMED, PatternState.ARCHIVED, PatternState.WRITEBACK_FAILED}
)


@dataclass(frozen=True)
class ReviewActionResult:
    """一次复核动作的结果（成功 + 账目，或失败 + 明确提示）。"""

    success: bool
    message: str  # 失败时是明确提示（非法跃迁/校验失败），不静默
    entry: ReviewEntry | None = None
    correction: CorrectionRecord | None = None


class ReviewPanel:
    """复核入口逻辑核心：四动作 + 必填理由校验 + 非法跃迁明确提示。

    动作只经 `ReviewLedger` 推进（状态机跃迁 + 人工动作账留痕），界面
    不直接改状态字段。
    """

    def __init__(self, ledger: ReviewLedger, state_machine: PatternStateMachine) -> None:
        self._ledger = ledger
        self._sm = state_machine

    @property
    def ledger(self) -> ReviewLedger:
        return self._ledger

    def confirm(self, pattern_id: str, actor: str, reason: str = "") -> ReviewActionResult:
        """确认：pending_review → confirmed（理由可选）。"""

        return self._execute("确认", lambda: self._ledger.confirm(pattern_id, actor, reason))

    def reject(self, pattern_id: str, actor: str, reason: str) -> ReviewActionResult:
        """改判不成立：pending_review → rejected（理由必填）。"""

        if not reason.strip():
            return ReviewActionResult(False, "改判不成立必须带理由（说清为什么不成立）")
        return self._execute("改判不成立", lambda: self._ledger.reject(pattern_id, actor, reason))

    def return_for_info(self, pattern_id: str, actor: str, reason: str) -> ReviewActionResult:
        """退回补录：pending_review → pending_info（理由必填，写明缺什么）。"""

        if not reason.strip():
            return ReviewActionResult(False, "退回补录必须带理由（写明缺什么证据）")
        return self._execute(
            "退回补录", lambda: self._ledger.return_for_info(pattern_id, actor, reason)
        )

    def correct(
        self,
        pattern_id: str,
        actor: str,
        reason: str,
        original_snapshot: dict,
        corrected_snapshot: dict,
    ) -> ReviewActionResult:
        """更正记录：已写回的族被改判时新增一条（原记录保留，只增不改）。"""

        if not reason.strip():
            return ReviewActionResult(False, "更正记录必须带理由")
        state = self._sm.state_of(pattern_id)
        if state not in _WRITTEN_BACK_STATES:
            return ReviewActionResult(
                False,
                f"更正记录仅对已写回的族（当前状态 {state.value}，未写回不可更正）",
            )
        try:
            correction = self._ledger.record_correction(
                pattern_id, original_snapshot, corrected_snapshot, actor, reason
            )
        except IllegalTransitionError as exc:
            return ReviewActionResult(False, f"非法操作（更正记录）：{exc}")
        return ReviewActionResult(
            True, "已新增更正记录（原记录保留，只增不改）", correction=correction
        )

    def _execute(self, action_name: str, action) -> ReviewActionResult:
        """执行动作：成功落账，非法跃迁/校验失败给明确提示（不静默）。"""

        try:
            entry = action()
        except IllegalTransitionError as exc:
            return ReviewActionResult(False, f"非法操作（{action_name}）：{exc}")
        except ValueError as exc:
            return ReviewActionResult(False, f"校验未通过（{action_name}）：{exc}")
        return ReviewActionResult(
            True,
            f"{action_name}成功：{entry.from_state} → {entry.to_state}（{entry.actor}）",
            entry=entry,
        )


class ReviewPanelWidget(QWidget):
    """复核面板界面：四动作入口 + 理由输入 + 明确提示标签。"""

    def __init__(
        self,
        panel: ReviewPanel,
        pattern_id: str,
        actor: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._panel = panel
        self._pattern_id = pattern_id
        self._actor = actor
        self.setObjectName("ReviewPanel")

        self._reason_input = QLineEdit()
        self._reason_input.setObjectName("reviewReason")
        self._reason_input.setPlaceholderText("理由（改判/退回补录/更正记录必填）")

        self._message_label = QLabel("")
        self._message_label.setObjectName("reviewMessage")
        self._message_label.setWordWrap(True)

        self._confirm_button = QPushButton("确认")
        self._reject_button = QPushButton("改判不成立")
        self._return_button = QPushButton("退回补录")
        self._correct_button = QPushButton("更正记录")

        buttons = QHBoxLayout()
        buttons.addWidget(self._confirm_button)
        buttons.addWidget(self._reject_button)
        buttons.addWidget(self._return_button)
        buttons.addWidget(self._correct_button)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"模式族：{pattern_id}"))
        layout.addWidget(self._reason_input)
        layout.addLayout(buttons)
        layout.addWidget(self._message_label)

        self._confirm_button.clicked.connect(self._on_confirm)
        self._reject_button.clicked.connect(self._on_reject)
        self._return_button.clicked.connect(self._on_return)
        self._correct_button.clicked.connect(self._on_correct)

    def message_text(self) -> str:
        return self._message_label.text()

    def set_reason(self, reason: str) -> None:
        self._reason_input.setText(reason)

    def _on_confirm(self) -> None:
        result = self._panel.confirm(self._pattern_id, self._actor, self._reason_input.text())
        self._message_label.setText(result.message)

    def _on_reject(self) -> None:
        result = self._panel.reject(self._pattern_id, self._actor, self._reason_input.text())
        self._message_label.setText(result.message)

    def _on_return(self) -> None:
        result = self._panel.return_for_info(self._pattern_id, self._actor, self._reason_input.text())
        self._message_label.setText(result.message)

    def _on_correct(self) -> None:
        # 更正记录需原/改判快照；界面入口用占位快照（真实快照由详情联动带入）
        result = self._panel.correct(
            self._pattern_id,
            self._actor,
            self._reason_input.text(),
            original_snapshot={"state": self._pattern_id},
            corrected_snapshot={"state": self._pattern_id, "corrected": True},
        )
        self._message_label.setText(result.message)
