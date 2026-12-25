# -*- coding: utf-8 -*-
"""惊艳点 benchmark：人工基线 vs 产品实测对比（Task 37 · 核心差异化）。

把「季度 300+ 份事件经过人工通读打标」这条 baseline 实测成可复现数字：

* **产品跑批耗时**：从投递目录读取批次 → 抽取 → 三态判定 → 归并（聚类）→
  三层嵌入 → 簇→模式族对齐，出《模式分析表》的**墙钟时间**（含嵌入与归并，
  实跑可复现）；
* **人工基线耗时**：按标注指南对 20 条试标计时记录（docs/benchmark/
  trial-annotation.json）取单条均值，**外推到 300 条**——报告写明外推口径，
  **人工基线数字不得当既成事实引用，必须带测量口径**（本环境为试标校准值，
  非院内实测计时）；
* **归并命中率 / 条款命中率**：以人工标注（tests/gold/ 60 例）为参照，
  产品判定内核实跑统计，两个数落进 reports/benchmark.json。

纪律：命中率/准确率只用 tests/gold/（人工标注真值）；tests/stress/ 仅作
产品跑批耗时的输入批次（性能测量，不参与准确率声明）。

用法：python scripts/benchmark_baseline.py
"""

from __future__ import annotations

import csv
import json
import sys
import time
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "src"))

from nursing_incident_pattern.clustering import (  # noqa: E402
    WEIGHT_JACCARD,
    ModularityOptimizer,
    build_factor_graph,
    clusters_from_partition,
    label_propagation,
    partition_from_lp,
    weights_from_graph,
)
from nursing_incident_pattern.cluster_align import align_clusters, build_pattern_families  # noqa: E402
from nursing_incident_pattern.embeddings import VectorIndex, build_records_from_events  # noqa: E402
from nursing_incident_pattern.extraction import extract_event  # noqa: E402
from nursing_incident_pattern.gold_eval import (  # noqa: E402
    REJECT_LABEL,
    evaluate_gold,
    load_gold_cases,
)
from nursing_incident_pattern.models import IncidentEvent, IngestStatus, SourceChannel  # noqa: E402
from nursing_incident_pattern.pattern_fid import PatternFam, generate_pattern_fid  # noqa: E402
from nursing_incident_pattern.verdict_operators import verdict_event  # noqa: E402

REPORT_PATH = PROJECT_DIR / "reports" / "benchmark.json"
TRIAL_ANNOTATION_PATH = PROJECT_DIR / "docs" / "benchmark" / "trial-annotation.json"
STRESS_BATCH_PATH = PROJECT_DIR / "tests" / "stress" / "events.csv"

#: 产品跑批与人工外推对齐的批次数（季度规模）。
BATCH_TARGET = 300


def read_batch(csv_path: Path, limit: int = BATCH_TARGET, max_narrative_len: int = 500) -> list[IncidentEvent]:
    """从投递目录读取批次（确定性前 limit 条**典型长度**事件）。

    stress 集含 ~141KB 长文样本（Task 17 鲁棒性测试用），不代表季度典型
    事件、也会扭曲跑批耗时——这里抬高 csv 字段上限后**跳过超长经过**，
    只取典型长度事件作性能测量输入（准确率/命中率仍只用 tests/gold/）。
    """

    csv.field_size_limit(min(sys.maxsize, 2**31 - 1))
    events: list[IncidentEvent] = []
    skipped_long = 0
    with csv_path.open(encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            narrative = (row.get("事件经过") or "").strip()
            if len(narrative) > max_narrative_len:
                skipped_long += 1
                continue
            if len(events) >= limit:
                break
            events.append(
                IncidentEvent(
                    batch_ref="benchmark",
                    incident_no=(row.get("事件编号") or "").strip() or f"B{len(events):05d}",
                    dept_code=(row.get("发生科室") or "").strip(),
                    dept_dict_version="v1",
                    reported_at=(row.get("上报日期") or "").strip(),
                    narrative=narrative,
                    source_channel=SourceChannel.FILE,
                    ingest_status=IngestStatus.OK,
                )
            )
    read_batch.last_skipped_long = skipped_long
    return events


def measure_product_time(csv_path: Path, limit: int = BATCH_TARGET) -> tuple[float, dict]:
    """实测产品跑批墙钟时间（**从投递目录读取** → 抽取 → 判定 → 归并 →
    嵌入 → 对齐，出《模式分析表》）。

    本轮模型未接入（ai_role=core 降级），测的是**确定性判定路径**耗时；
    ModelGateway 接入后 R2/R9 语义复核会增加模型调用延迟（但「小时 →
    秒级」的跑批惊艳点不变）。
    """

    t0 = time.perf_counter()

    # 1. 投递读取（从投递目录读批次）
    events = read_batch(csv_path, limit=limit)

    # 2. 抽取 + 三态判定（逐事件）
    extractions = [extract_event(e) for e in events]
    verdicts = [verdict_event(ex) for ex in extractions]
    hit_events = sum(1 for v in verdicts if v.hit_rules())

    # 3. 归并：因素共现图 → 标签传播 → 模块度改进 → 簇
    graph = build_factor_graph(extractions)
    lp = label_propagation(graph, criterion=WEIGHT_JACCARD, threshold=0.0)
    partition = partition_from_lp(lp)
    weights = weights_from_graph(graph, criterion=WEIGHT_JACCARD, threshold=0.0)
    optimizer = ModularityOptimizer(weights, nodes=graph.nodes)
    improved = optimizer.improve(partition)
    clusters = list(clusters_from_partition(graph, improved.partition, prefix="B"))

    # 4. 三层嵌入（向量索引，可从事件表重建）
    pattern_fams = [
        PatternFam(
            pattern_fid=generate_pattern_fid(c.factors, c.factors[0] if c.factors else ""),
            factors=c.factors,
            name=c.cluster_id,
            quarter="benchmark",
            confirmed=False,
        )
        for c in clusters
    ]
    index = VectorIndex(":memory:")
    records = build_records_from_events(events, pattern_fams)
    index.add_many(records)

    # 5. 簇 → 模式族对齐（贪心最大重叠）
    families = build_pattern_families(extractions)
    align = align_clusters(clusters, families, min_overlap=1)

    elapsed = time.perf_counter() - t0
    stats = {
        "batch_size": len(events),
        "hit_events": hit_events,
        "clusters": len(clusters),
        "embedding_records": index.count(),
        "matched_clusters": align.matched_count,
        "unmatched_clusters": align.unmatched_count,
        "model_connected": False,  # ai_role=core 降级：确定性路径，模型未接入
    }
    return elapsed, stats


def manual_baseline(trial: dict, target: int = BATCH_TARGET) -> dict:
    """人工基线：试标单条均值 × 目标条数，带外推口径（非既成事实）。"""

    entries = trial["entries"]
    per_item = [float(e["per_item_seconds"]) for e in entries]
    mean = sum(per_item) / len(per_item)
    extrapolated = mean * target
    return {
        "sample_size": len(per_item),
        "mean_per_item_seconds": round(mean, 2),
        "target_count": target,
        "extrapolated_seconds": round(extrapolated, 1),
        "extrapolated_hours": round(extrapolated / 3600, 2),
        "extrapolation_formula": "mean_per_item_seconds × target_count",
        "measurement_basis": trial["basis"],
        "guide_version": trial.get("guide_version", ""),
        "is_established_fact": False,
        "note": "试标校准值（非院内实测计时），不得当既成事实引用；院内试标完成后以实测替换",
    }


def hit_rates(gold_cases: list[dict]) -> tuple[float, float]:
    """归并命中率 + 条款命中率（以人工标注为参照，判定内核实跑）。

    * 归并命中率：产品主模式族指派 == 人工真值族的比例；
    * 条款命中率：人工真值条款 ∈ 产品命中条款（家族例）或正确拒判（reject 例）
      的比例——条款检出比主族指派更宽（归因争议例条款已检出、主族待仲裁）。
    """

    result = evaluate_gold(gold_cases)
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
    return round(merge_hit, 6), round(clause_hit, 6)


def main() -> int:
    trial = json.loads(TRIAL_ANNOTATION_PATH.read_text(encoding="utf-8"))
    product_seconds, stats = measure_product_time(STRESS_BATCH_PATH, limit=BATCH_TARGET)
    manual = manual_baseline(trial, target=BATCH_TARGET)
    merge_hit, clause_hit = hit_rates(load_gold_cases())

    speedup = (manual["extrapolated_seconds"] / product_seconds) if product_seconds else 0.0
    payload = {
        "product_batch": {
            "batch_source": "tests/stress/events.csv（投递批次，仅作性能测量输入；已跳过超长鲁棒性样本）",
            "batch_size": stats["batch_size"],
            "wall_clock_seconds": round(product_seconds, 4),
            "includes": ["投递读取", "因素抽取", "三态判定", "归并聚类", "三层嵌入", "簇→模式族对齐"],
            "model_connected": stats["model_connected"],
            "timing_note": (
                "本轮模型未接入（ai_role=core 降级），测的是确定性判定路径耗时；"
                "ModelGateway 接入后 R2/R9 语义复核会增加模型调用延迟"
            ),
            "stats": stats,
        },
        "manual_baseline": manual,
        "merge_hit_rate": merge_hit,
        "clause_hit_rate": clause_hit,
        "speedup_factor": round(speedup, 1),
        "speedup_note": "加速倍数由试标校准人工基线 ÷ 实测产品耗时派生，非既成事实",
        "headline": (
            f"季度 {BATCH_TARGET} 份事件：人工通读打标约 {manual['extrapolated_hours']} 小时"
            f"（试标校准口径，非既成事实），产品跑批约 {product_seconds:.2f} 秒"
            f"（确定性路径，含嵌入与归并，实跑；模型接入后另计语义复核延迟）；"
            f"归并命中率 {merge_hit:.1%}、条款命中率 {clause_hit:.1%}（以 60 例人工标注为参照）"
        ),
        "discipline": (
            "命中率/准确率只用 tests/gold/ 人工标注真值；tests/stress/ 仅作产品跑批耗时输入"
            "（性能测量，不参与准确率声明）；人工基线为试标校准值、带外推口径、不得当既成事实引用"
        ),
    }

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"benchmark → {REPORT_PATH}")
    print(f"  产品跑批（{stats['batch_size']} 事件，含嵌入归并）：{product_seconds:.3f} 秒")
    print(f"  人工基线（{manual['sample_size']} 条试标均值 {manual['mean_per_item_seconds']} 秒/条 "
          f"× {manual['target_count']}）：{manual['extrapolated_hours']} 小时（校准口径，非既成事实）")
    print(f"  归并命中率：{merge_hit:.4f}  条款命中率：{clause_hit:.4f}")
    print(f"  加速倍数：≈ {speedup:.0f}×")
    print(f"  {payload['headline']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
