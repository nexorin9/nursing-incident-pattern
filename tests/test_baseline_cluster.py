"""退化档基线聚类验收（Task 8 · 核心差异化 · 对照实现）。

覆盖：与核心分区同构的输出结构、三类边界（单因素簇 / 无因素事件 /
全部事件共享同一因素）、确定性可复现、可解释并入依据、阈值行为，
以及接真实投递样例的端到端 sanity。

对照纪律：基线不建模、不迭代、参数公开；Task 26 的核心↔基线对照
读取同一 `PartitionResult` 结构，若基线某批表现更好须如实记录。
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from nursing_incident_pattern.baseline_cluster import (
    DEFAULT_MERGE_THRESHOLD,
    baseline_partition,
)
from nursing_incident_pattern.clustering import FactorCluster, PartitionResult
from nursing_incident_pattern.extraction import EventExtraction, FactorExtraction
from nursing_incident_pattern.ingest.file_reader import CsvFileReader
from nursing_incident_pattern.models import IngestStatus, SourceChannel

PROJECT_DIR = Path(__file__).resolve().parents[1]
SAMPLES = PROJECT_DIR / "tests" / "samples"


def _extraction(incident_no: str, rule_ids: tuple[str, ...], signal: str = "asserted") -> EventExtraction:
    return EventExtraction(
        incident_no=incident_no,
        batch_ref="t8",
        source_file="test.csv",
        source_line=2,
        narrative="",
        factors=tuple(
            FactorExtraction(
                rule_id=rule_id,
                factor=rule_id,
                elements_missing=(rule_id,),
                elements_present=(),
                elements_unknown=(),
                evidence_sentence="",
                evidence_start=0,
                evidence_end=0,
                decidability="可判定",
            )
            for rule_id in rule_ids
        ),
        signal=signal,
    )


# -- 结构对齐（Task 26 直接读取的前提）--------------------------------------


def test_output_structure_matches_partition_contract():
    """基线产出 PartitionResult + FactorCluster：簇 id / 成员事件 / 因素集合齐备。"""

    result = baseline_partition([_extraction("E1", ("R1", "R2")), _extraction("E2", ("R3",))])
    assert isinstance(result, PartitionResult)
    assert isinstance(result.clusters, tuple)
    for cluster in result.clusters:
        assert isinstance(cluster, FactorCluster)
        assert cluster.cluster_id
        assert cluster.factors
        assert cluster.event_ids
        assert isinstance(cluster.event_overlap, dict)
    # 每个成员事件都有重叠度记录
    for cluster in result.clusters:
        for event_id in cluster.event_ids:
            assert cluster.event_overlap.get(event_id, 0) >= 1


def test_baseline_result_is_readable_by_same_consumer_as_core():
    """同构性：基线簇可被「按事件重叠度读簇」的统一消费逻辑处理。"""

    result = baseline_partition(
        [_extraction("E1", ("R2", "R3")), _extraction("E2", ("R2", "R3", "R4"))]
    )
    # 消费逻辑只依赖 PartitionResult 契约字段，不依赖具体实现
    total_assigned = sum(len(cluster.event_ids) for cluster in result.clusters)
    assert total_assigned + len(result.unassigned_events) == 2


# -- 三类边界 ----------------------------------------------------------------


def test_single_factor_cluster_merges_all():
    """单因素簇：全部事件同一因素 → 一个簇。"""

    extractions = [_extraction(f"E{i}", ("R1",)) for i in range(5)]
    result = baseline_partition(extractions)
    assert len(result.clusters) == 1
    assert result.clusters[0].factors == ("R1",)
    assert len(result.clusters[0].event_ids) == 5
    assert result.unassigned_events == ()


def test_events_without_factors_go_to_unassigned_not_guessed():
    """无因素事件进「无法归属」桶，不猜不并不进任何簇。"""

    extractions = [
        _extraction("E1", ("R1",)),
        _extraction("E2", (), signal="undecidable"),
        _extraction("E3", (), signal="pending_only"),
    ]
    result = baseline_partition(extractions)
    assert result.unassigned_events == ("E2", "E3")
    assert all("E2" not in cluster.event_ids for cluster in result.clusters)
    assert all("E3" not in cluster.event_ids for cluster in result.clusters)


def test_all_events_sharing_one_factor_merge_into_one_cluster():
    """全部事件共享同一因素且重合度过阈 → 聚成一簇（原型逐步扩张）。"""

    extractions = [
        _extraction("E1", ("R3",)),
        _extraction("E2", ("R3", "R4")),   # J({R3},{R3,R4})=0.5 ≥ 0.5
        _extraction("E3", ("R3", "R4", "R5")),  # J 与原型 {R3,R4} = 2/3
    ]
    result = baseline_partition(extractions)
    assert len(result.clusters) == 1
    assert result.clusters[0].factors == ("R3", "R4", "R5")
    assert set(result.clusters[0].event_ids) == {"E1", "E2", "E3"}


def test_disjoint_factor_sets_stay_separate():
    """因素集合不相交 → 各自成簇（基线不做传递归并）。"""

    result = baseline_partition(
        [_extraction("E1", ("R1", "R2")), _extraction("E2", ("R3", "R4"))]
    )
    assert len(result.clusters) == 2
    assert {cluster.factors for cluster in result.clusters} == {("R1", "R2"), ("R3", "R4")}


# -- 确定性与可解释 ----------------------------------------------------------


def test_deterministic_under_shuffled_input_order():
    """两次运行（含打乱输入顺序）结果一致。"""

    extractions = [
        _extraction("E1", ("R1", "R2")),
        _extraction("E2", ("R2", "R3")),
        _extraction("E3", ("R1",)),
        _extraction("E4", ("R4",)),
        _extraction("E5", ("R2", "R3")),
    ]
    first = baseline_partition(extractions)
    shuffled = list(extractions)
    random.Random(7).shuffle(shuffled)
    second = baseline_partition(shuffled)
    assert first == second


def test_merge_evidence_records_overlap_values():
    """每个簇给出聚合所依据的因素重合度数值（可解释输出）。"""

    extractions = [
        _extraction("E1", ("R3",)),
        _extraction("E2", ("R3", "R4")),
    ]
    result = baseline_partition(extractions)
    evidence = result.diagnostics["merge_evidence"]
    assert evidence, "缺并入依据"
    cluster_id = result.clusters[0].cluster_id
    assert cluster_id in evidence
    assert evidence[cluster_id]["E1"] == 1.0  # 首事件自立簇，重合度记 1
    assert evidence[cluster_id]["E2"] == pytest.approx(0.5)  # 并入时与原型 Jaccard
    assert result.diagnostics["merge_threshold"] == DEFAULT_MERGE_THRESHOLD


def test_invalid_threshold_raises():
    with pytest.raises(ValueError):
        baseline_partition([_extraction("E1", ("R1",))], merge_threshold=0.0)
    with pytest.raises(ValueError):
        baseline_partition([_extraction("E1", ("R1",))], merge_threshold=1.5)


def test_threshold_one_forbids_merging_differing_sets():
    """阈值=1.0：因素集不完全相同就不并（对照实验用的极端档）。"""

    extractions = [
        _extraction("E1", ("R3",)),
        _extraction("E2", ("R3", "R4")),
    ]
    result = baseline_partition(extractions, merge_threshold=1.0)
    assert len(result.clusters) == 2


# -- 接真实投递样例的端到端 sanity -------------------------------------------


def test_baseline_on_real_dirty_sample():
    """真实形态样例：读入 → 抽取 → 基线分区，空经过事件进无法归属桶。"""

    reader = CsvFileReader(batch_ref="t8-sample")
    read = reader.read_batch(SAMPLES, "t8-sample")
    from nursing_incident_pattern.extraction import extract_events

    results = extract_events(read.events)
    partition = baseline_partition(results)
    assert partition.clusters, "样例应产出至少一个簇"
    assert "<EX-007>" in partition.unassigned_events, "空事件经过应进无法归属桶"
    assigned = sum(len(cluster.event_ids) for cluster in partition.clusters)
    assert assigned + len(partition.unassigned_events) == len(read.events)
    # 簇内因素都是条款 ID
    for cluster in partition.clusters:
        for factor in cluster.factors:
            assert factor.startswith("R") and factor[1:].isdigit()
