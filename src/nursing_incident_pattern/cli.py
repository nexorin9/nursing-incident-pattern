"""CLI 运维通道（窗口之外的无人值守跑批与排障入口）。

本项目的现场入口是桌面窗口与托盘；CLI 只承担「一条命令跑一遍」的场景，
与窗口共用同一业务层，不复制逻辑。

当前子命令：

* `index` —— 从投递目录建立本批次索引，输出带制度条款依据的模式判定表。
* `theme` —— 设计令牌与主题体检（重新生成 `theme.qss`、查控件覆盖与裸值）。
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path

from .anchoring import anchor_events
from .config import load_config, mask_secret
from .ingest.file_reader import CsvFileReader
from .models import VerdictStatus
from .runlog import RunSummary, compute_run_summary, default_state_dir
from .sanitize import sanitize_batch, sanitize_event
from .ui import theme as theme_layer

#: 判定表列顺序（下游导出与写回体都按这个口径读）。
OUTPUT_COLUMNS = [
    "batch_ref",
    "incident_no",
    "dept_code",
    "reported_at",
    "rule_id",
    "rule_name",
    "factor",
    "evidence",
    "source_file",
    "source_line",
    "verdict_status",
    "reject_reason",
]


def cmd_index(args: argparse.Namespace) -> int:
    """建立本批次索引：投递目录 → 事件 → 条款判定 → 判定表。"""

    config = load_config(inbox=args.inbox, out=args.out, batch=args.batch)
    if not config.inbox_dir.is_dir():
        print(f"投递目录不存在：{config.inbox_dir}", file=sys.stderr)
        return 2

    reader = CsvFileReader(batch_ref=config.batch_ref, encoding_chain=config.encoding_chain)
    result = reader.read_batch(config.inbox_dir, config.batch_ref)

    # 覆盖不全闸门（spec 2.1 A2）：任一页失败置 coverage_incomplete 的批次
    # 不得直接进分析——提示人工核对缺页，除非显式 --allow-incomplete。
    if getattr(result, "coverage_incomplete", False) and not getattr(args, "allow_incomplete", False):
        print(
            f"批次 {config.batch_ref} 覆盖不全（缺页 {result.missing_pages}）：该批不得直接进分析。",
            file=sys.stderr,
        )
        print("请人工核对缺页后重取，或加 --allow-incomplete 显式继续。", file=sys.stderr)
        return 3

    # 脱敏扫描（Task 40 入库路径）：逐条扫描事件经过，命中可识别信息即
    # 整条拒收（ingest_status=rejected + reject_reason），不截断后继续处理。
    # anchor_event 自动跳过 ingest_status=rejected 的事件；拒收计数进批次
    # 摘要与不可解析清单。incident_no 仅作院内关联键，不扫。
    batch_scan = sanitize_batch(result.events)
    sanitized_events = [sanitize_event(e) for e in result.events]
    hits = anchor_events(sanitized_events)

    config.out_csv.parent.mkdir(parents=True, exist_ok=True)
    with config.out_csv.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=OUTPUT_COLUMNS)
        writer.writeheader()
        for hit in hits:
            writer.writerow({column: getattr(hit, column) for column in OUTPUT_COLUMNS})

    matched = [hit for hit in hits if hit.verdict_status is VerdictStatus.MATCHED]
    undecidable = [hit for hit in hits if hit.verdict_status is VerdictStatus.UNDECIDABLE]
    no_basis = [hit for hit in hits if hit.verdict_status is VerdictStatus.NO_BASIS]
    rules_touched = sorted({hit.rule_id for hit in matched})

    print(f"批次 {config.batch_ref}：读取 {len(result.events)} 条事件")
    if batch_scan.rejected_count:
        print(
            f"  脱敏扫描整条拒收 {batch_scan.rejected_count} 条（命中可识别信息，"
            f"不打码继续用），计入不可解析清单"
        )
    print(
        f"  来源文件 {result.files_seen} 个（失败跳过 {result.files_failed} 个）"
        f"；空行 {reader.counters['blank_rows']} 行；坏行 {reader.counters['bad_rows']} 行"
    )
    if reader.missing_columns():
        for name, missing in reader.missing_columns().items():
            print(f"  整批拒收 {name}：缺列 {'、'.join(missing)}")
    print(
        f"  判定：命中条款 {len(matched)} 条（触及 {'、'.join(rules_touched) or '无'}）"
        f"；不可判定 {len(undecidable)} 条；待确认 {len(no_basis)} 条"
    )
    print(f"  产物：{config.out_csv}（{len(hits)} 行）")
    return 0


def cmd_theme(args: argparse.Namespace) -> int:
    """设计令牌与主题体检：重新生成主题，并报控件覆盖与裸值。"""

    tokens = theme_layer.load_tokens()
    if args.write:
        target = theme_layer.write_theme_qss(palette=args.palette)
        print(f"已按令牌重新生成主题：{target}（{args.palette}）")

    qss_text = theme_layer.build_theme_qss(tokens, palette=args.palette)
    report = theme_layer.theme_report(tokens, qss_text)
    coverage = theme_layer.control_coverage(qss_text)

    print(f"令牌源：{theme_layer.TOKENS_RELPATH.as_posix()}（v{report['token_version']}）")
    print(f"配色方案：{args.palette}")
    print(
        f"  控件覆盖：{report['control_count']} 类"
        f"（阈值 ≥{theme_layer.MIN_CONTROL_COVERAGE}）"
    )
    for state, names in coverage["states"].items():
        print(f"  {state}：{len(names)} 类控件（{'、'.join(names[:6])}{'…' if len(names) > 6 else ''}）")
    print(f"  主题文件裸尺寸：{'无' if not report['bare_sizes'] else '、'.join(report['bare_sizes'])}")
    print(f"  产品代码裸色值：{'无' if not report['bare_hex'] else '、'.join(report['bare_hex'])}")
    print(f"  图标清单：Lucide SVG {report['icon_count']} 枚（emoji 0）")
    print(f"  动效档位：{' / '.join(str(value) for value in report['motion_durations'])} ms（减少动效时全部归零）")
    print(f"  体检结论：{'通过' if report['ok'] else '不通过'}")
    return 0 if report["ok"] else 1


def run_doctor() -> list[tuple[str, str, str]]:
    """逐项自检：返回 [(项, 状态, 详情)]，状态 ∈ pass/fail/skip。

    密钥只报存在与否（`mask_secret` 脱敏，绝不报明文）；端点/目录非密钥可显示。
    """

    checks: list[tuple[str, str, str]] = []
    # Python 版本
    py_ok = sys.version_info >= (3, 10)
    checks.append(("Python 版本", "pass" if py_ok else "fail", sys.version.split()[0]))
    # PySide6（未装跳过——CLI 运维通道可无头跑，窗口需要）
    try:
        import PySide6

        checks.append(("PySide6 版本", "pass", str(getattr(PySide6, "__version__", "已安装"))))
    except ImportError:
        checks.append(("PySide6", "skip", "未安装（CLI 可无头跑，窗口需要）"))
    # 依赖包
    for dep in ("httpx", "openpyxl", "numpy"):
        try:
            __import__(dep)
            checks.append((f"依赖 {dep}", "pass", ""))
        except ImportError:
            checks.append((f"依赖 {dep}", "fail", "未安装"))
    # 凭据（只报存在与否，脱敏，无明文）
    for env in ("NURSING_QC_TOKEN", "MODEL_API_KEY", "EMR_API_TOKEN"):
        val = os.environ.get(env, "").strip()
        checks.append(
            (
                f"凭据 {env}",
                "pass" if val else "fail",
                mask_secret(val) if val else "«未配置»（见 .env.example）",
            )
        )
    # 模型端点（未配置跳过；端点非密钥可显示）
    base = os.environ.get("MODEL_BASE_URL", "").strip()
    checks.append(
        (
            "模型端点 MODEL_BASE_URL",
            "pass" if base else "skip",
            base or "未配置（模型不可达时命名/说明降级确定性基线）",
        )
    )
    # 状态目录可写（SQLite 日志与运行态落用户目录状态区）
    state_dir = default_state_dir()
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        probe = state_dir / ".doctor_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        checks.append(("状态目录可写", "pass", str(state_dir)))
    except OSError as exc:
        checks.append(("状态目录可写", "fail", str(exc)))
    # 投递目录位置
    inbox = Path(os.environ.get("NIP_INBOX_DIR", "inbox"))
    checks.append(
        (
            "投递目录",
            "pass" if inbox.is_dir() else "skip",
            str(inbox.resolve()) + ("" if inbox.is_dir() else "（不存在）"),
        )
    )
    return checks


def cmd_doctor(args) -> int:
    """doctor 自检：逐项通过/失败/跳过，无明文密钥。"""

    checks = run_doctor()
    print("doctor 自检（逐项通过/失败/跳过）：")
    fail_count = 0
    for item, status, detail in checks:
        label = {"pass": "通过", "fail": "失败", "skip": "跳过"}[status]
        line = f"  [{label}] {item}"
        if detail:
            line += f"：{detail}"
        print(line)
        if status == "fail":
            fail_count += 1
    print(f"结论：检查 {len(checks)} 项，失败 {fail_count} 项")
    print("密钥只报存在与否（无明文）；运行态落用户目录状态区（不在项目子目录）。")
    return 0 if fail_count == 0 else 1


def cmd_report(args) -> int:
    """report：跑投递批次 → 运行摘要六项计数（收/拒收/聚类/待确认/拒判/写回）。"""

    config = load_config(inbox=args.inbox, out=args.out, batch=args.batch)
    if not config.inbox_dir.is_dir():
        print(f"投递目录不存在：{config.inbox_dir}", file=sys.stderr)
        return 2
    reader = CsvFileReader(batch_ref=config.batch_ref, encoding_chain=config.encoding_chain)
    result = reader.read_batch(config.inbox_dir, config.batch_ref)
    batch_scan = sanitize_batch(result.events)
    sanitized = [sanitize_event(e) for e in result.events]
    hits = anchor_events(sanitized)
    summary = compute_run_summary(
        events_received=len(result.events),
        events_rejected=batch_scan.rejected_count,
        clusters=len({h.rule_id for h in hits if h.rule_id}),
        hits=hits,
        written_back=0,  # 写回是单独动作（report 默认不含）
    )
    print(f"批次 {config.batch_ref} 运行摘要（六项计数）：")
    data = summary.to_dict()
    for key in RunSummary.SIX_COUNTS:
        print(f"  {key}：{data[key]}")
    return 0


def cmd_benchmark(args) -> int:
    """benchmark：判定内核基准（归并/条款命中率，以 60 例金标准人工标注为参照）。"""

    from .gold_eval import REJECT_LABEL, evaluate_gold, load_gold_cases

    cases = load_gold_cases()
    result = evaluate_gold(cases)
    total = len(result.predictions)
    merge_hit = sum(1 for p in result.predictions if p.correct) / total if total else 0.0
    clause_hit_count = 0
    for p in result.predictions:
        if p.expected == REJECT_LABEL:
            if p.predicted == REJECT_LABEL:
                clause_hit_count += 1
        elif p.expected in p.hits:
            clause_hit_count += 1
    clause_hit = clause_hit_count / total if total else 0.0
    print("benchmark（判定内核 · 以 60 例金标准人工标注为参照）：")
    print(f"  归并命中率：{merge_hit:.4f}")
    print(f"  条款命中率：{clause_hit:.4f}")
    print(f"  拒判率：{result.reject_rate:.4f}（下限 ≥0.15，宁可拒判不可误判）")
    print(f"  precision/recall：{result.micro_precision:.4f}/{result.micro_recall:.4f}")
    print("完整基准（人工基线试标外推 + 产品跑批耗时）见 scripts/benchmark_baseline.py → reports/benchmark.json")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nursing-incident-pattern",
        description="护理不良事件模式分析系统 · 运维通道",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    index = sub.add_parser("index", help="从投递目录建立本批次索引，输出带条款依据的模式判定表")
    index.add_argument("--inbox", default=None, help="投递目录（默认取环境变量 NIP_INBOX_DIR 或 ./inbox）")
    index.add_argument("--out", default=None, help="输出判定表路径（默认 NIP_OUT_CSV 或 out/patterns.csv）")
    index.add_argument("--batch", default=None, help="批次号（默认取投递目录名）")
    index.add_argument(
        "--allow-incomplete",
        action="store_true",
        help="覆盖不全的批次仍显式进分析（默认阻断并提示人工核对缺页）",
    )
    index.set_defaults(func=cmd_index)

    theme = sub.add_parser("theme", help="设计令牌与主题体检（查控件覆盖、焦点态与裸值）")
    theme.add_argument("--check", action="store_true", help="只体检不写文件（默认行为）")
    theme.add_argument("--write", action="store_true", help="按令牌重新生成 theme.qss")
    theme.add_argument("--palette", choices=["light", "dark"], default="light", help="配色方案（默认浅色）")
    theme.set_defaults(func=cmd_theme)

    doctor = sub.add_parser("doctor", help="逐项自检运行环境（通过/失败/跳过，密钥无明文）")
    doctor.set_defaults(func=cmd_doctor)

    report = sub.add_parser("report", help="跑投递批次并输出运行摘要六项计数")
    report.add_argument("--inbox", default=None, help="投递目录（默认 NIP_INBOX_DIR 或 ./inbox）")
    report.add_argument("--out", default=None, help="输出路径（默认 NIP_OUT_CSV 或 out/patterns.csv）")
    report.add_argument("--batch", default=None, help="批次号（默认取投递目录名）")
    report.set_defaults(func=cmd_report)

    benchmark = sub.add_parser("benchmark", help="判定内核基准（归并/条款命中率，以金标准为参照）")
    benchmark.set_defaults(func=cmd_benchmark)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
