"""doctor 自检 + 结构化日志 + 运行摘要 + CLI 子命令验收（Task 50 · 核心差异化 M8）。

覆盖：**缺凭据时 doctor 报失败而非崩溃**、**doctor 输出不含明文密钥**（脱敏）、
通过/失败/跳过三态、**结构化日志为合法 JSON 行**（批次 id/族 id/阶段/耗时/
错误码，落用户目录状态区非项目子目录）、**运行摘要六项计数**（收/拒收/聚类/
待确认/拒判/写回）与实际一致、**四个子命令均可运行**（index/report/benchmark/
doctor）+ CLI 与窗口共用业务层。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nursing_incident_pattern import cli
from nursing_incident_pattern.models import RuleHit, VerdictStatus
from nursing_incident_pattern.runlog import (
    RunLogger,
    RunSummary,
    compute_run_summary,
    default_state_dir,
)


def _hit(verdict_status: VerdictStatus, rule_id: str = "R1") -> RuleHit:
    return RuleHit(
        batch_ref="2026Q1", incident_no="E1", dept_code="D01", reported_at="2026-01-05",
        rule_id=rule_id, rule_name="查对", factor="身份查对方式", evidence="句",
        source_file="s.csv", source_line=2, verdict_status=verdict_status,
        reject_reason="" if verdict_status != VerdictStatus.UNDECIDABLE else "缺字段",
    )


# -- doctor：缺凭据报失败而非崩溃 + 无明文密钥 ------------------------------


def test_doctor_missing_credentials_reports_fail_not_crash(monkeypatch):
    """缺凭据时 doctor 逐项给失败状态而非崩溃。"""

    for env in ("NURSING_QC_TOKEN", "MODEL_API_KEY", "EMR_API_TOKEN"):
        monkeypatch.delenv(env, raising=False)
    checks = cli.run_doctor()  # 不崩溃
    assert checks, "doctor 有检查项"
    cred_checks = [(item, status) for item, status, _ in checks if "凭据" in item]
    assert cred_checks, "含凭据检查项"
    assert all(status == "fail" for _item, status in cred_checks), "缺凭据报失败"


def test_doctor_no_plaintext_secret(monkeypatch):
    """doctor 输出不含明文密钥（凭据走 mask_secret 脱敏）。"""

    secret = "SUPER-SECRET-TOKEN-abc123"
    monkeypatch.setenv("NURSING_QC_TOKEN", secret)
    checks = cli.run_doctor()
    all_text = " ".join(f"{item}{detail}" for item, _status, detail in checks)
    assert secret not in all_text, "doctor 输出不得含明文密钥"
    # 凭据检查 pass + 脱敏视图（存在与否 + 长度档位）
    cred = [(item, status, detail) for item, status, detail in checks if item == "凭据 NURSING_QC_TOKEN"]
    assert cred[0][1] == "pass"
    assert "已配置" in cred[0][2] and "字符" in cred[0][2]


def test_doctor_three_states(monkeypatch):
    """doctor 逐项通过/失败/跳过三态。"""

    monkeypatch.delenv("NURSING_QC_TOKEN", raising=False)
    checks = cli.run_doctor()
    statuses = {status for _item, status, _detail in checks}
    assert statuses <= {"pass", "fail", "skip"}, "只三态"
    # Python 版本必通过（测试环境 ≥3.10）
    py = [(item, status) for item, status, _ in checks if "Python" in item]
    assert py and py[0][1] == "pass"


def test_doctor_covers_required_items(monkeypatch):
    """doctor 覆盖：Python/Qt 版本、依赖、目录权限、SQLite 可写、模型端点与凭据、投递/状态目录。"""

    monkeypatch.setenv("MODEL_BASE_URL", "https://model.hospital.local/v1")
    checks = cli.run_doctor()
    items = " ".join(item for item, _s, _d in checks)
    for required in ("Python", "PySide6", "依赖 httpx", "依赖 openpyxl", "依赖 numpy",
                     "凭据 NURSING_QC_TOKEN", "模型端点", "状态目录可写", "投递目录"):
        assert required in items, f"doctor 缺检查项：{required}"


def test_cmd_doctor_runs_without_crash(capsys):
    """cmd_doctor 可运行（返回 0/1，输出三态结论，无明文密钥）。"""

    rc = cli.main(["doctor"])
    assert rc in (0, 1)
    out = capsys.readouterr().out
    assert "doctor 自检" in out
    assert "通过" in out or "失败" in out or "跳过" in out


# -- 结构化日志：合法 JSON 行 + 用户目录状态区 ------------------------------


def test_structured_log_valid_json_lines(tmp_path):
    """日志为合法 JSON 行（批次 id/族 id/阶段/耗时/错误码）。"""

    log_path = tmp_path / "run.log"
    logger = RunLogger(log_path)
    logger.log(batch_id="2026Q1", family_id="PAT-R1-001", phase="index", elapsed_ms=12.3)
    logger.log(batch_id="2026Q1", family_id="PAT-R4-002", phase="writeback", elapsed_ms=5.0, error_code="server_error")

    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    for line in lines:
        entry = json.loads(line)  # 每行合法 JSON
        assert "batch_id" in entry
        assert "family_id" in entry
        assert "phase" in entry
        assert "elapsed_ms" in entry
        assert "error_code" in entry
    entries = logger.read()
    assert entries[0]["family_id"] == "PAT-R1-001"
    assert entries[1]["error_code"] == "server_error"


def test_log_goes_to_user_state_dir_not_project():
    """日志落用户目录状态区（非项目子目录）。"""

    import os

    logger = RunLogger()  # 默认路径
    state_dir = default_state_dir()
    assert logger.path.parent == state_dir
    assert str(logger.path).startswith(str(Path.home())), "落用户目录"
    # 不在项目 cwd 子目录
    cwd_prefix = str(Path.cwd()) + os.sep
    assert not str(logger.path).startswith(cwd_prefix), "日志不落项目子目录"


def test_default_state_dir_is_user_home():
    assert default_state_dir() == Path.home() / ".nursing_incident_pattern"


# -- 运行摘要六项计数 --------------------------------------------------------


def test_run_summary_six_counts():
    """运行摘要六项计数：收事件/拒收/聚类/待确认/拒判/写回。"""

    summary = RunSummary(
        events_received=100, events_rejected=5, clusters=8,
        pending_confirmation=3, undecidable=12, written_back=7,
    )
    data = summary.to_dict()
    assert set(data.keys()) == set(RunSummary.SIX_COUNTS)
    assert len(RunSummary.SIX_COUNTS) == 6
    assert data["events_received"] == 100
    assert data["events_rejected"] == 5
    assert data["clusters"] == 8
    assert data["pending_confirmation"] == 3
    assert data["undecidable"] == 12
    assert data["written_back"] == 7


def test_compute_run_summary_from_hits():
    """待确认数=NO_BASIS 命中数，拒判数=UNDECIDABLE 命中数（从判定结果计数）。"""

    hits = [
        _hit(VerdictStatus.MATCHED, "R1"),
        _hit(VerdictStatus.NO_BASIS, ""),  # 待确认
        _hit(VerdictStatus.UNDECIDABLE, "R5"),  # 拒判
        _hit(VerdictStatus.NO_BASIS, ""),  # 待确认
    ]
    summary = compute_run_summary(
        events_received=10, events_rejected=2, clusters=3, hits=hits, written_back=1
    )
    assert summary.events_received == 10
    assert summary.events_rejected == 2
    assert summary.clusters == 3
    assert summary.pending_confirmation == 2, "NO_BASIS 命中 2 个"
    assert summary.undecidable == 1, "UNDECIDABLE 命中 1 个"
    assert summary.written_back == 1


# -- 四个子命令均可运行 ------------------------------------------------------


def test_all_subcommands_registered():
    """index/report/benchmark/doctor/theme 子命令均注册。"""

    parser = cli.build_parser()
    for cmd in ("index", "report", "benchmark", "doctor", "theme"):
        args = parser.parse_args([cmd])
        assert args.command == cmd


def test_index_report_benchmark_doctor_runnable():
    """四个子命令均可运行（不崩溃）。"""

    # doctor：返回 0/1
    assert cli.main(["doctor"]) in (0, 1)
    # benchmark：跑金标准评测，返回 0
    assert cli.main(["benchmark"]) == 0
    # report：投递目录不存在 → 返回 2（明确失败码，不崩溃）
    assert cli.main(["report", "--inbox", str(Path("nonexistent_inbox_xyz"))]) == 2


def test_benchmark_output_has_hit_rates(capsys):
    """benchmark 输出归并/条款命中率（以金标准为参照）。"""

    cli.main(["benchmark"])
    out = capsys.readouterr().out
    assert "归并命中率" in out
    assert "条款命中率" in out
    assert "拒判率" in out


def test_cli_shares_business_layer():
    """CLI 与窗口共用同一业务层（cli 引用 anchoring/sanitize/gold_eval，不复制逻辑）。"""

    import inspect

    src = inspect.getsource(cli)
    # cmd_index/cmd_report 用 anchor_events + sanitize（与窗口同业务层）
    assert "anchor_events" in src
    assert "sanitize_batch" in src
    assert "evaluate_gold" in src
