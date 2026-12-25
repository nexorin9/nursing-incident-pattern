"""托盘常驻 + 投递目录监听 + 待复核角标 + 顶栏降级告警（M10 · Task 47）。

桌面常驻形态的运行面：

* **托盘图标 + 菜单**（打开主窗口 / 建索引 / 退出）与**待复核角标**计数；
* **投递目录监听**：新批次落地即**提示**建索引，**不自动跑**（建索引是
  人工触发的运维动作，与 CLI `index` 同口径）；
* **顶栏降级告警条**：模型不可达 / 写回 pending_writeback / 批次覆盖不全
  三类告警的**展示与解除**；
* **关闭即隐藏、退出才结束进程**：关窗口不退出进程（状态在 SQLite，关
  进程不丢状态），托盘「退出」才结束；**重启后待复核计数恢复**（状态落
  SQLite patterns 表，重新打开即可恢复角标）。

逻辑组件（`InboxWatcher` / `TopbarAlerts` / `PendingReviewBadge` /
`ResidentAppController` / `TrayController`）均为可测纯逻辑（回调而非 Qt
信号，offscreen 可测）；`QSystemTrayIcon` 在支持的环境尽力接线，不支持
（如无系统托盘）时降级为菜单逻辑，不影响角标/告警/监听行为。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

# -- 顶栏降级告警三类 --------------------------------------------------------

ALERT_MODEL_UNREACHABLE = "model_unreachable"
ALERT_WRITEBACK_PENDING = "writeback_pending"
ALERT_COVERAGE_INCOMPLETE = "coverage_incomplete"

ALERT_TYPES: tuple[str, ...] = (
    ALERT_MODEL_UNREACHABLE,
    ALERT_WRITEBACK_PENDING,
    ALERT_COVERAGE_INCOMPLETE,
)

ALERT_LABELS: dict[str, str] = {
    ALERT_MODEL_UNREACHABLE: "模型不可达：已降级确定性基线，命名与说明未生成，状态停 draft",
    ALERT_WRITEBACK_PENDING: "写回 pending_writeback：退避超次，待人工重试（顶栏告警）",
    ALERT_COVERAGE_INCOMPLETE: "批次覆盖不全：有缺页，须人工核对后重取或显式继续",
}


@dataclass
class TopbarAlerts:
    """顶栏降级告警条：三类告警的展示与解除。"""

    _active: dict[str, str] = field(default_factory=dict)  # alert_type → message

    def raise_alert(self, alert_type: str, message: str = "") -> None:
        """展示告警（三类之一）；message 缺省用标准文案。"""

        if alert_type not in ALERT_TYPES:
            raise ValueError(f"未知告警类型：{alert_type}（三类：{ALERT_TYPES}）")
        self._active[alert_type] = message or ALERT_LABELS[alert_type]

    def dismiss(self, alert_type: str) -> None:
        """解除告警。"""

        self._active.pop(alert_type, None)

    def is_active(self, alert_type: str) -> bool:
        return alert_type in self._active

    def active_alerts(self) -> tuple[str, ...]:
        """当前 active 的告警类型（确定性顺序）。"""

        return tuple(t for t in ALERT_TYPES if t in self._active)

    def message_for(self, alert_type: str) -> str:
        return self._active.get(alert_type, "")

    def clear(self) -> None:
        self._active.clear()


# -- 投递目录监听 ------------------------------------------------------------


class InboxWatcher:
    """投递目录监听：新批次落地即提示建索引，**不自动跑**。

    `on_batch_detected` 回调（批次路径）在检测到新批次时触发——只提示，
    建索引是人工触发的运维动作（与 CLI `index` 同口径），监听器绝不自动
    执行建索引。
    """

    def __init__(
        self,
        inbox_dir: str | Path,
        on_batch_detected: Callable[[Path], None] | None = None,
    ) -> None:
        self._inbox = Path(inbox_dir)
        self._on_batch_detected = on_batch_detected
        self._known: set[str] = set()  # 已知批次（文件.stem）

    def scan(self) -> list[Path]:
        """扫描投递目录的批次文件（CSV）。"""

        if not self._inbox.is_dir():
            return []
        return sorted(self._inbox.glob("*.csv"))

    def check_new_batches(self) -> list[Path]:
        """检查新批次：stem 不在已知集里的 CSV → 提示（回调）+ 返回新批次。

        **不自动跑建索引**——只提示。已提示过的批次不再重复提示。
        """

        new_batches: list[Path] = []
        for path in self.scan():
            if path.stem not in self._known:
                self._known.add(path.stem)
                new_batches.append(path)
                if self._on_batch_detected is not None:
                    self._on_batch_detected(path)  # 提示建索引（不自动执行）
        return new_batches

    def mark_known(self, batches: list[str | Path]) -> None:
        """把给定批次标记为已知（启动时把已在投的批次视为已知，只对**新**落地提示）。"""

        for batch in batches:
            self._known.add(Path(batch).stem)


# -- 待复核角标（SQLite 持久化，重启恢复）-----------------------------------


class PendingReviewBadge:
    """待复核角标计数：status=pending_review 的模式族数。

    状态落 SQLite patterns 表（Task 18 storage），**重启后计数恢复**
    （重新打开同一 DB 即可恢复角标，关进程不丢状态）。
    """

    def __init__(self, repository) -> None:
        self._repo = repository

    def count(self) -> int:
        """待复核计数（pending_review 状态的模式族数）。"""

        return sum(1 for p in self._repo.patterns() if p.get("status") == "pending_review")

    def badge_text(self) -> str:
        """角标文本（有计数才显示）。"""

        n = self.count()
        return f"待复核 {n}" if n else ""


# -- 关闭即隐藏、退出才结束进程 ---------------------------------------------


class ResidentAppController:
    """常驻行为控制：关窗口=隐藏（不退出进程），托盘退出=结束进程。

    关进程不丢状态（状态在 SQLite）；退出是唯一结束进程的入口。
    """

    def __init__(self, on_exit: Callable[[], None] | None = None) -> None:
        self._on_exit = on_exit
        self._hidden = False
        self._exited = False

    def on_window_close(self) -> None:
        """关闭窗口 → 隐藏（进程仍在，状态在 SQLite 不丢）。"""

        self._hidden = True

    def on_tray_exit(self) -> None:
        """托盘退出 → 结束进程（唯一退出入口）。"""

        self._exited = True
        if self._on_exit is not None:
            self._on_exit()

    @property
    def is_hidden(self) -> bool:
        return self._hidden

    @property
    def is_exited(self) -> bool:
        return self._exited

    @property
    def process_alive_after_close(self) -> bool:
        """关窗口后进程是否仍在（隐藏≠退出）。"""

        return not self._exited


# -- 托盘控制器（菜单 + 角标 + 告警 + 监听）---------------------------------


@dataclass
class TrayController:
    """托盘常驻控制器：菜单（打开主窗口/建索引/退出）+ 角标 + 告警 + 监听。

    `QSystemTrayIcon` 在支持的环境尽力接线；这里以纯逻辑暴露菜单动作与
    角标/告警/监听状态，offscreen 可测。
    """

    badge: PendingReviewBadge
    alerts: TopbarAlerts
    inbox_watcher: InboxWatcher | None = None
    app_controller: ResidentAppController | None = None

    #: 菜单项（打开主窗口 / 建索引 / 退出）。
    MENU_LABELS: tuple[str, ...] = ("打开主窗口", "建索引", "退出")

    def menu_labels(self) -> tuple[str, ...]:
        return self.MENU_LABELS

    def trigger_open_main_window(self) -> None:
        """菜单「打开主窗口」：从隐藏恢复显示（关窗口是隐藏，不是退出）。"""

        if self.app_controller is not None:
            self.app_controller._hidden = False

    def trigger_index(self) -> None:
        """菜单「建索引」：人工触发的运维动作（监听器只提示不自动跑）。"""

        # 建索引由 CLI/窗口执行；托盘菜单只触发，不在此自动跑。
        return None

    def trigger_exit(self) -> None:
        """菜单「退出」：结束进程（唯一退出入口）。"""

        if self.app_controller is not None:
            self.app_controller.on_tray_exit()

    def badge_text(self) -> str:
        return self.badge.badge_text()

    def active_alerts(self) -> tuple[str, ...]:
        return self.alerts.active_alerts()

    def check_inbox(self) -> list[Path]:
        """检查投递目录新批次（提示建索引，不自动跑）。"""

        if self.inbox_watcher is None:
            return []
        return self.inbox_watcher.check_new_batches()

    def try_wire_system_tray(self) -> bool:
        """尽力接线 QSystemTrayIcon（支持则 True，无系统托盘降级 False）。"""

        try:
            from PySide6.QtGui import QIcon
            from PySide6.QtWidgets import QMenu, QSystemTrayIcon

            if not QSystemTrayIcon.isSystemTrayAvailable():
                return False
            tray = QSystemTrayIcon()
            tray.setIcon(QIcon())
            menu = QMenu()
            for label in self.MENU_LABELS:
                menu.addAction(label)
            tray.setContextMenu(menu)
            tray.show()
            self._tray = tray
            return True
        except Exception:
            return False
