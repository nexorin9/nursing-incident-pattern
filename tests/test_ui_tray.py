"""托盘常驻 + 投递监听 + 角标 + 顶栏告警验收（Task 47 · 核心差异化 M10）。

覆盖：**批次提示用例**（新批次落地即提示建索引、不自动跑、不重复提示）、
**角标计数用例**（pending_review 模式族数）、**告警条三类用例**（模型不可达
/ 写回 pending / 覆盖不全的展示与解除）、**重启恢复用例**（状态落 SQLite，
重启后待复核计数恢复）、**关闭即隐藏退出才结束进程**、托盘菜单三动作、
监听器只提示不自动建索引。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.storage.db import Database
from nursing_incident_pattern.ui.tray import (
    ALERT_COVERAGE_INCOMPLETE,
    ALERT_MODEL_UNREACHABLE,
    ALERT_TYPES,
    ALERT_WRITEBACK_PENDING,
    InboxWatcher,
    PendingReviewBadge,
    ResidentAppController,
    TopbarAlerts,
    TrayController,
)


# -- 批次提示用例（监听只提示，不自动跑建索引）------------------------------


def test_inbox_watcher_notifies_new_batch(tmp_path):
    """新批次落地即提示建索引（回调触发），不自动跑。"""

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    notified: list = []
    watcher = InboxWatcher(inbox, on_batch_detected=notified.append)

    # 初始无批次
    assert watcher.check_new_batches() == []
    assert notified == []

    # 新批次落地 → 提示（回调收到批次路径）
    (inbox / "2026Q1.csv").write_text("事件编号,发生科室,上报日期,事件经过\n", encoding="utf-8")
    new = watcher.check_new_batches()
    assert len(new) == 1
    assert new[0].stem == "2026Q1"
    assert len(notified) == 1, "提示建索引（回调）"
    assert notified[0].stem == "2026Q1"
    # 监听器只提示，不自动跑建索引（无索引产物副作用——回调仅通知）
    # 已提示过的批次不再重复提示
    assert watcher.check_new_batches() == []
    assert len(notified) == 1, "不重复提示同一批次"


def test_inbox_watcher_mark_known_no_notify(tmp_path):
    """mark_known 把已在投批次视为已知，只对新落地提示。"""

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "old.csv").write_text("h\n", encoding="utf-8")
    notified: list = []
    watcher = InboxWatcher(inbox, on_batch_detected=notified.append)
    watcher.mark_known(["old"])  # 启动时视为已知
    assert watcher.check_new_batches() == []
    assert notified == []
    # 新批次仍提示
    (inbox / "new.csv").write_text("h\n", encoding="utf-8")
    assert len(watcher.check_new_batches()) == 1
    assert len(notified) == 1


def test_inbox_watcher_missing_dir_no_crash(tmp_path):
    """投递目录不存在 → 不崩（返回空）。"""

    watcher = InboxWatcher(tmp_path / "nonexistent")
    assert watcher.check_new_batches() == []


# -- 角标计数用例 ------------------------------------------------------------


def test_badge_count_pending_review(tmp_path):
    """待复核角标 = pending_review 状态的模式族数。"""

    db = Database(tmp_path / "state.db")
    repo = db.child("batch:2026Q1")
    repo.insert_pattern("P1", name="身份查对缺失族", status="pending_review")
    repo.insert_pattern("P2", name="交接班族", status="confirmed")
    repo.insert_pattern("P3", name="危急值族", status="pending_review")
    repo.insert_pattern("P4", name="草稿族", status="draft")
    badge = PendingReviewBadge(repo)
    assert badge.count() == 2, "只数 pending_review"
    assert badge.badge_text() == "待复核 2"
    db.close()


def test_badge_text_empty_when_zero(tmp_path):
    db = Database(tmp_path / "state.db")
    repo = db.child("ns")
    badge = PendingReviewBadge(repo)
    assert badge.count() == 0
    assert badge.badge_text() == "", "零计数不显示角标"
    db.close()


# -- 重启恢复用例（状态落 SQLite）------------------------------------------


def test_restart_recovery_badge_count(tmp_path):
    """关进程不丢状态：重启（重开同一 SQLite）后待复核计数恢复。"""

    db_path = tmp_path / "state.db"
    # 首运行：落两个 pending_review
    db1 = Database(db_path)
    repo1 = db1.child("batch:2026Q1")
    repo1.insert_pattern("P1", status="pending_review")
    repo1.insert_pattern("P2", status="pending_review")
    assert PendingReviewBadge(repo1).count() == 2
    db1.close()

    # 「重启」：重开同一 SQLite → 角标计数恢复
    db2 = Database(db_path)
    repo2 = db2.child("batch:2026Q1")
    badge2 = PendingReviewBadge(repo2)
    assert badge2.count() == 2, "重启后待复核计数恢复（状态在 SQLite）"
    assert badge2.badge_text() == "待复核 2"
    db2.close()


def test_restart_after_status_change(tmp_path):
    """状态变更落 SQLite → 重启后计数反映最新状态。"""

    db_path = tmp_path / "state.db"
    db1 = Database(db_path)
    repo1 = db1.child("ns")
    repo1.insert_pattern("P1", status="pending_review")
    repo1.set_pattern_status("P1", "confirmed")  # 复核通过
    db1.close()
    db2 = Database(db_path)
    repo2 = db2.child("ns")
    assert PendingReviewBadge(repo2).count() == 0, "重启后反映最新状态（已确认）"
    db2.close()


# -- 告警条三类用例 ----------------------------------------------------------


def test_topbar_alerts_three_types():
    """三类降级告警各自展示与解除。"""

    alerts = TopbarAlerts()
    # 模型不可达
    alerts.raise_alert(ALERT_MODEL_UNREACHABLE)
    assert alerts.is_active(ALERT_MODEL_UNREACHABLE)
    assert "模型不可达" in alerts.message_for(ALERT_MODEL_UNREACHABLE)
    # 写回 pending_writeback
    alerts.raise_alert(ALERT_WRITEBACK_PENDING)
    assert alerts.is_active(ALERT_WRITEBACK_PENDING)
    assert "pending_writeback" in alerts.message_for(ALERT_WRITEBACK_PENDING)
    # 批次覆盖不全
    alerts.raise_alert(ALERT_COVERAGE_INCOMPLETE)
    assert alerts.is_active(ALERT_COVERAGE_INCOMPLETE)
    assert set(alerts.active_alerts()) == set(ALERT_TYPES)
    # 解除
    alerts.dismiss(ALERT_MODEL_UNREACHABLE)
    assert not alerts.is_active(ALERT_MODEL_UNREACHABLE)
    assert len(alerts.active_alerts()) == 2


def test_topbar_alerts_unknown_type_raises():
    alerts = TopbarAlerts()
    with pytest.raises(ValueError):
        alerts.raise_alert("unknown_alert")


def test_topbar_alerts_custom_message():
    alerts = TopbarAlerts()
    alerts.raise_alert(ALERT_MODEL_UNREACHABLE, "自定义：端点 X 不可达")
    assert alerts.message_for(ALERT_MODEL_UNREACHABLE) == "自定义：端点 X 不可达"


# -- 关闭即隐藏、退出才结束进程 ---------------------------------------------


def test_close_hides_quit_exits():
    """关窗口=隐藏（进程仍在），托盘退出=结束进程（唯一退出入口）。"""

    exited: list[bool] = []
    controller = ResidentAppController(on_exit=lambda: exited.append(True))

    # 关窗口 → 隐藏，进程仍在
    controller.on_window_close()
    assert controller.is_hidden is True
    assert controller.is_exited is False
    assert controller.process_alive_after_close is True, "关闭窗口进程仍在"
    assert exited == [], "关窗口不触发退出"

    # 托盘退出 → 结束进程
    controller.on_tray_exit()
    assert controller.is_exited is True
    assert exited == [True], "退出触发结束进程"


def test_tray_menu_and_badge_and_alerts(tmp_path):
    """托盘控制器：菜单三动作（打开主窗口/建索引/退出）+ 角标 + 告警。"""

    db = Database(tmp_path / "state.db")
    repo = db.child("ns")
    repo.insert_pattern("P1", status="pending_review")
    badge = PendingReviewBadge(repo)
    alerts = TopbarAlerts()
    app = ResidentAppController()
    controller = TrayController(badge=badge, alerts=alerts, app_controller=app)

    assert controller.menu_labels() == ("打开主窗口", "建索引", "退出")
    assert controller.badge_text() == "待复核 1"

    # 告警经控制器可见
    alerts.raise_alert(ALERT_WRITEBACK_PENDING)
    assert controller.active_alerts() == (ALERT_WRITEBACK_PENDING,)

    # 退出 → app_controller 结束
    controller.trigger_exit()
    assert app.is_exited is True

    # 打开主窗口 → 从隐藏恢复
    app.on_window_close()
    assert app.is_hidden is True
    controller.trigger_open_main_window()
    assert app.is_hidden is False
    db.close()


def test_tray_controller_inbox_check(tmp_path):
    """托盘控制器集成投递监听（只提示不自动跑）。"""

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    notified: list = []
    watcher = InboxWatcher(inbox, on_batch_detected=notified.append)
    db = Database(tmp_path / "state.db")
    controller = TrayController(
        badge=PendingReviewBadge(db.child("ns")), alerts=TopbarAlerts(), inbox_watcher=watcher
    )
    (inbox / "2026Q2.csv").write_text("h\n", encoding="utf-8")
    new = controller.check_inbox()
    assert len(new) == 1
    assert len(notified) == 1, "提示建索引（不自动跑）"
    db.close()
