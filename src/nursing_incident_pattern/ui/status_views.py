"""空态 / 错态 / 加载态面板与提示条。

核查类界面最忌讳「一片空白让人猜」。这三个面板统一给四样东西：

* 一枚图标（形状表意，不靠颜色单独表意）；
* 一句话说清**现在是什么情况**；
* 一句话说清**为什么**（错态才给）；
* 一句话给出**下一步动作**——空态与错态都必须落到可执行的动作上，
  写「暂无数据」等于把问题推回给用户。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import icons, theme

#: 提示条等级 → 图标颜色角色。
LEVEL_COLOR_ROLES = {
    "danger": "danger",
    "warning": "warning",
    "success": "success",
    "info": "primary",
    "neutral": "text_secondary",
}


class BannerBar(QWidget):
    """顶部提示条 / 制度依据条。

    `level` 取 `danger` / `warning` / `info` / `success` / `neutral`，
    与 `theme.template.qss` 里 `#banner[level=...]` 的规则一一对应。
    """

    def __init__(
        self,
        level: str = "neutral",
        text: str = "",
        icon_name: str = "triangle-alert",
        tokens: dict | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens if tokens is not None else theme.cached_tokens()
        self._level = level
        self._icon_name = icon_name

        self.setObjectName("banner")
        self.setProperty("level", level)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(
            self._space(3), self._space(2), self._space(3), self._space(2)
        )
        layout.setSpacing(self._space(2))

        self._icon_label = QLabel()
        layout.addWidget(self._icon_label)

        self._text_label = QLabel(text)
        self._text_label.setProperty("role", "muted")
        self._text_label.setWordWrap(True)
        layout.addWidget(self._text_label, 1)

        self._refresh_icon()
        self.set_text(text)

    def set_text(self, text: str) -> None:
        """换文案（不换图标与等级）。"""

        self._text_label.setText(text)

    def text(self) -> str:
        """当前文案（测试与后续功能任务读取用）。"""

        return self._text_label.text()

    def set_level(self, level: str, icon_name: str | None = None) -> None:
        """换等级（danger / warning / info / success / neutral）。"""

        self._level = level
        if icon_name:
            self._icon_name = icon_name
        self.setProperty("level", level)
        self._refresh_icon()
        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def _refresh_icon(self) -> None:
        role = LEVEL_COLOR_ROLES.get(self._level, "text_secondary")
        self._icon_label.setPixmap(
            icons.icon_pixmap(
                self._icon_name,
                color=theme.color(role, tokens=self._tokens),
                tokens=self._tokens,
            )
        )

    def _space(self, key: str) -> int:
        return int(theme.token(f"space.{key}", self._tokens))


class StatePanel(QFrame):
    """三态通用面板。"""

    def __init__(
        self,
        state: str,
        icon_name: str,
        title: str,
        reason: str = "",
        hint: str = "",
        action_text: str = "",
        icon_color_role: str = "text_secondary",
        tokens: dict | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._state = state
        self._tokens = tokens if tokens is not None else theme.cached_tokens()
        self.setObjectName("card")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            self._space(6), self._space(8), self._space(6), self._space(8)
        )
        layout.setSpacing(self._space(3))
        layout.addStretch(1)

        icon_label = QLabel()
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        color = theme.color(icon_color_role, tokens=self._tokens)
        icon_label.setPixmap(
            icons.icon_pixmap(icon_name, color=color, tokens=self._tokens)
        )
        layout.addWidget(icon_label)

        title_label = QLabel(title)
        title_label.setProperty("role", "sectionTitle")
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_label.setWordWrap(True)
        layout.addWidget(title_label)

        self._reason_label: QLabel | None = None
        if reason:
            self._reason_label = QLabel(reason)
            self._reason_label.setProperty("role", "muted")
            if state == "error":
                self._reason_label.setProperty("state", "error")
            self._reason_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._reason_label.setWordWrap(True)
            layout.addWidget(self._reason_label)

        self._hint_label: QLabel | None = None
        if hint:
            self._hint_label = QLabel(hint)
            self._hint_label.setProperty("role", "caption")
            self._hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._hint_label.setWordWrap(True)
            layout.addWidget(self._hint_label)

        if state == "loading":
            progress = QProgressBar()
            progress.setRange(0, 0)  # 不确定进度：不知道还要跑多久时不谎报
            progress.setTextVisible(False)
            progress.setFixedHeight(self._space(2))
            layout.addWidget(progress)

        self.action_button: QPushButton | None = None
        if action_text:
            self.action_button = QPushButton(action_text)
            self.action_button.setProperty("variant", "ghost")
            self.action_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.action_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            row = QHBoxLayout()
            row.addStretch(1)
            row.addWidget(self.action_button)
            row.addStretch(1)
            layout.addLayout(row)

        layout.addStretch(1)

    # ── 改文案（页面复用，不反复新建） ──────────────────────────

    def set_reason(self, text: str) -> None:
        """换错态原因。"""

        if self._reason_label is None:
            return
        self._reason_label.setText(text)
        self._reason_label.setProperty("state", "error")
        self._reason_label.style().unpolish(self._reason_label)
        self._reason_label.style().polish(self._reason_label)

    def set_hint(self, text: str) -> None:
        """换下一步动作提示。"""

        if self._hint_label is not None:
            self._hint_label.setText(text)

    # ── 令牌取值 ────────────────────────────────────────────────

    def _space(self, key: str) -> int:
        return int(theme.token(f"space.{key}", self._tokens))

    @property
    def state(self) -> str:
        """面板状态（`empty` / `error` / `loading`）。"""

        return self._state


def empty_panel(
    title: str = "本季度还没有可分析的事件",
    hint: str = "把各科室的《护理不良事件报告表》放进投递目录，再点「建立本季度索引」。",
    action_text: str = "选择投递目录",
    tokens: dict | None = None,
    parent=None,
) -> StatePanel:
    """空态：投递目录里还没有本批次的事件表。"""

    return StatePanel(
        state="empty",
        icon_name="folder-input",
        title=title,
        hint=hint,
        action_text=action_text,
        icon_color_role="text_secondary",
        tokens=tokens,
        parent=parent,
    )


def error_panel(
    reason: str = "这一批没能建起索引。",
    hint: str = "先核对投递目录里的列名模板与文件编码，再用 doctor 子命令跑一次自检。",
    action_text: str = "看排查建议",
    tokens: dict | None = None,
    parent=None,
) -> StatePanel:
    """错态：给出原因与下一步动作，不做沉默重试。"""

    return StatePanel(
        state="error",
        icon_name="circle-alert",
        title="本批次没能建立索引",
        reason=reason,
        hint=hint,
        action_text=action_text,
        icon_color_role="danger",
        tokens=tokens,
        parent=parent,
    )


def loading_panel(
    title: str = "正在建立本季度索引",
    hint: str = "读投递目录 → 切分事件经过 → 抽取护理因素 → 归并模式族。",
    action_text: str = "取消",
    tokens: dict | None = None,
    parent=None,
) -> StatePanel:
    """加载态：说清现在跑到哪一步，不给假进度；带「取消」入口。"""

    return StatePanel(
        state="loading",
        icon_name="loader-circle",
        title=title,
        hint=hint,
        action_text=action_text,
        icon_color_role="primary",
        tokens=tokens,
        parent=parent,
    )


# ── 错态分级（Task 49）：模型不可达 / 写回 pending / 覆盖不全三类 ──────────

ERROR_MODEL_UNREACHABLE = "model_unreachable"
ERROR_WRITEBACK_PENDING = "writeback_pending"
ERROR_COVERAGE_INCOMPLETE = "coverage_incomplete"

ERROR_TYPES: tuple[str, ...] = (
    ERROR_MODEL_UNREACHABLE,
    ERROR_WRITEBACK_PENDING,
    ERROR_COVERAGE_INCOMPLETE,
)

#: 三类错态各有原因与处理建议（分级展示，不做沉默重试）。
ERROR_TYPE_PRESETS: dict[str, dict[str, str]] = {
    ERROR_MODEL_UNREACHABLE: {
        "title": "模型不可达，已降级确定性基线",
        "reason": "模型服务连不上（超时 / 连接失败 / 5xx）。",
        "hint": "命名与说明标「未生成（模型不可达）」，状态停 draft 不推进；"
        "核对 MODEL_BASE_URL 与服务状态后重试。",
    },
    ERROR_WRITEBACK_PENDING: {
        "title": "写回 pending_writeback，待人工重试",
        "reason": "写回退避超次（5xx 重试耗尽），报告未写出院外质控端。",
        "hint": "状态停 pending_writeback 不丢；核对外写回端与凭据"
        "（NURSING_QC_BASE_URL / NURSING_QC_TOKEN）后人工重试写回。",
    },
    ERROR_COVERAGE_INCOMPLETE: {
        "title": "批次覆盖不全，须人工核对",
        "reason": "有缺页未取到，本批不是完整数据。",
        "hint": "人工核对缺页后重取，或加 --allow-incomplete 显式继续；"
        "覆盖不全的批次不得直接进分析。",
    },
}


def graded_error_panel(
    error_type: str, tokens: dict | None = None, parent=None
) -> StatePanel:
    """错态分级展示：三类错态（模型不可达/写回 pending/覆盖不全）各有原因与建议。"""

    if error_type not in ERROR_TYPE_PRESETS:
        raise ValueError(f"未知错态类型：{error_type}（三类：{ERROR_TYPES}）")
    preset = ERROR_TYPE_PRESETS[error_type]
    return StatePanel(
        state="error",
        icon_name="circle-alert",
        title=preset["title"],
        reason=preset["reason"],
        hint=preset["hint"],
        action_text="看排查建议",
        icon_color_role="danger",
        tokens=tokens,
        parent=parent,
    )
