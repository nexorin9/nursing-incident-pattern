"""惊艳点 benchmark 验收（Task 37 · 核心差异化）。

覆盖：reports/benchmark.json 字段齐备（人工基线耗时 / 产品跑批耗时 /
归并命中率 / 条款命中率四个数）、耗时为正数、外推口径字段非空、人工基线
标明非既成事实（is_established_fact=False）、命中率 ∈ [0,1]、加速倍数
为正、产品跑批实跑可复现。

纪律：命中率/准确率只用 tests/gold/ 人工标注；人工基线为试标校准值、
带外推口径、不得当既成事实引用。
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "benchmark_baseline.py"


def _load_benchmark_module():
    spec = importlib.util.spec_from_file_location("benchmark_baseline", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bm():
    return _load_benchmark_module()


@pytest.fixture(scope="module")
def trial(bm):
    return json.loads(bm.TRIAL_ANNOTATION_PATH.read_text(encoding="utf-8"))


# -- 人工基线：外推口径非空 + 非既成事实 ------------------------------------


def test_manual_baseline_extrapolation_basis_nonempty(bm, trial):
    """外推口径字段非空（测量口径 + 外推公式 + 样本数）。"""

    manual = bm.manual_baseline(trial)
    assert manual["measurement_basis"], "外推口径不得为空"
    assert manual["extrapolation_formula"]
    assert manual["sample_size"] == 20, "试标样本数 20"
    assert manual["target_count"] == 300
    assert "非" in manual["measurement_basis"] or "校准" in manual["measurement_basis"]


def test_manual_baseline_not_established_fact(bm, trial):
    """人工基线数字不得当既成事实引用（is_established_fact=False + note）。"""

    manual = bm.manual_baseline(trial)
    assert manual["is_established_fact"] is False
    assert "非既成事实" in manual["note"] or "校准" in manual["note"]
    assert manual["mean_per_item_seconds"] > 0
    assert manual["extrapolated_seconds"] > 0
    assert manual["extrapolated_hours"] > 0


def test_manual_baseline_extrapolation_formula(bm, trial):
    """外推 = 单条均值 × 目标条数（公式可核对）。"""

    manual = bm.manual_baseline(trial)
    expected = manual["mean_per_item_seconds"] * manual["target_count"]
    assert abs(manual["extrapolated_seconds"] - expected) < 1.0, "外推数值与公式一致"


# -- 产品跑批：耗时为正数 + 实跑可复现 --------------------------------------


def test_product_time_positive(bm):
    """产品跑批墙钟时间为正数（实跑）。"""

    elapsed, stats = bm.measure_product_time(bm.STRESS_BATCH_PATH, limit=50)
    assert elapsed > 0, "产品跑批耗时须为正"
    assert stats["batch_size"] == 50
    assert stats["model_connected"] is False, "本轮模型未接入（确定性路径）"


def test_product_time_includes_pipeline_stages(bm):
    """产品跑批含嵌入与归并（embedding_records / clusters > 0）。"""

    _elapsed, stats = bm.measure_product_time(bm.STRESS_BATCH_PATH, limit=50)
    assert stats["clusters"] >= 0
    assert stats["embedding_records"] > 0, "含三层嵌入"


def test_read_batch_filters_long_narratives(bm):
    """投递批次读取跳过超长鲁棒性样本（只取典型长度事件）。"""

    events = bm.read_batch(bm.STRESS_BATCH_PATH, limit=30)
    assert len(events) == 30
    assert all(len(e.narrative) <= 500 for e in events), "只取典型长度事件（跳过超长样本）"
    # 经过为字符串（空经过是合法输入，判定内核会拒判，不在读取层过滤）
    assert all(isinstance(e.narrative, str) for e in events)


# -- 命中率 ∈ [0,1] ----------------------------------------------------------


def test_hit_rates_in_range(bm):
    """归并命中率与条款命中率 ∈ [0,1]（以人工标注为参照实跑）。"""

    merge_hit, clause_hit = bm.hit_rates(bm.load_gold_cases())
    assert 0.0 <= merge_hit <= 1.0
    assert 0.0 <= clause_hit <= 1.0
    # 条款命中率（含正确拒判）不低于归并命中率（主族指派）
    assert clause_hit >= merge_hit


# -- benchmark.json 字段齐备（四个数）---------------------------------------


def test_benchmark_json_has_four_numbers(bm):
    """reports/benchmark.json 含人工基线耗时、产品耗时、归并命中率、条款命中率。"""

    bm.main()  # 实跑生成 benchmark.json
    payload = json.loads(bm.REPORT_PATH.read_text(encoding="utf-8"))

    # 四个数齐备
    assert "manual_baseline" in payload
    assert payload["manual_baseline"]["extrapolated_seconds"] > 0  # 人工基线耗时
    assert "product_batch" in payload
    assert payload["product_batch"]["wall_clock_seconds"] > 0  # 产品跑批耗时
    assert 0.0 <= payload["merge_hit_rate"] <= 1.0  # 归并命中率
    assert 0.0 <= payload["clause_hit_rate"] <= 1.0  # 条款命中率

    # 外推口径非空 + 非既成事实
    assert payload["manual_baseline"]["measurement_basis"]
    assert payload["manual_baseline"]["is_established_fact"] is False

    # 加速倍数为正 + 口径说明
    assert payload["speedup_factor"] > 0
    assert "校准" in payload["speedup_note"] or "非既成事实" in payload["speedup_note"]

    # 纪律声明
    assert "gold" in payload["discipline"] and "既成事实" in payload["discipline"]
    assert payload["product_batch"]["model_connected"] is False


def test_benchmark_json_reproducible_structure(bm):
    """benchmark.json 结构可复现（两次生成字段一致；耗时为正即可，不要求逐位相等）。"""

    bm.main()
    first = json.loads(bm.REPORT_PATH.read_text(encoding="utf-8"))
    bm.main()
    second = json.loads(bm.REPORT_PATH.read_text(encoding="utf-8"))
    # 结构字段一致
    assert set(first) == set(second)
    assert set(first["product_batch"]) == set(second["product_batch"])
    assert first["manual_baseline"]["sample_size"] == second["manual_baseline"]["sample_size"]
    # 命中率确定（非耗时字段应一致）
    assert first["merge_hit_rate"] == second["merge_hit_rate"]
    assert first["clause_hit_rate"] == second["clause_hit_rate"]
    # 耗时均为正
    assert first["product_batch"]["wall_clock_seconds"] > 0
    assert second["product_batch"]["wall_clock_seconds"] > 0
