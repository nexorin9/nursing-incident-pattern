"""合成压力集生成器验收（Task 17 · 数据获取）。

覆盖：固定种子确定性（两次运行 events.csv 逐字节一致）、规模 ≥500、
manifest 字段齐备与形态分布、模板库每族 ≥6 种写法、四类负样本模板、
未登记同义写法（漏挂腕带/护栏未拉起/通知家属未到位）、断网降级
（--source public --no-network → local_fallback）、GB18030 子集可解码、
A1 摄入鲁棒性（超长/空经过/空白科室/重复编号不崩）。

纪律：压力集只测鲁棒性与容量，**不参与任何准确率声明**；本测试不计算
precision/recall，与 tests/gold/ 物理分开（见 tests/stress/README.md）。
"""

from __future__ import annotations

import csv
import hashlib
import json
import sys
from pathlib import Path

import pytest

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "scripts"))

import gen_stress_set  # noqa: E402
from gen_stress_set import (  # noqa: E402
    FACTOR_TEMPLATES,
    NEGATIVE_TEMPLATES,
    generate,
)

STRESS_DIR = PROJECT_DIR / "tests" / "stress"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# -- 确定性（固定种子两次运行逐字节一致）------------------------------------


def test_fixed_seed_is_byte_identical(tmp_path):
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"
    generate(out1, count=500, seed=20260901, source="local", no_network=False)
    generate(out2, count=500, seed=20260901, source="local", no_network=False)
    assert _sha256(out1 / "events.csv") == _sha256(out2 / "events.csv"), "events.csv 两次运行须逐字节一致"
    assert _sha256(out1 / "events_gbk.csv") == _sha256(out2 / "events_gbk.csv")
    # manifest 除生成时间外确定性字段一致
    m1 = json.loads((out1 / "manifest.json").read_text(encoding="utf-8"))
    m2 = json.loads((out2 / "manifest.json").read_text(encoding="utf-8"))
    assert m1["count"] == m2["count"] and m1["seed"] == m2["seed"] and m1["source"] == m2["source"]
    assert m1["form_distribution"] == m2["form_distribution"]


def test_different_seed_diverges(tmp_path):
    out1 = tmp_path / "s1"
    out2 = tmp_path / "s2"
    generate(out1, count=500, seed=20260901, source="local", no_network=False)
    generate(out2, count=500, seed=99999999, source="local", no_network=False)
    assert _sha256(out1 / "events.csv") != _sha256(out2 / "events.csv"), "不同种子应产出不同数据"


# -- 规模与 manifest ---------------------------------------------------------


def test_count_at_least_500(tmp_path):
    out = tmp_path / "stress"
    manifest = generate(out, count=500, seed=20260901, source="local", no_network=False)
    assert manifest["count"] >= 500
    # 压力集含超长单元格（> 131072），读前先抬字段上限（与 A1 _ensure_field_size_limit 同）
    csv.field_size_limit(100 * 1024 * 1024)
    with (out / "events.csv").open(encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) - 1 >= 500, "events.csv 数据行须 ≥500"


def test_manifest_fields_complete(tmp_path):
    out = tmp_path / "stress"
    manifest = generate(out, count=500, seed=12345, source="local", no_network=False)
    for field in ("count", "source", "seed", "generated_at", "form_distribution", "files", "discipline"):
        assert field in manifest, f"manifest 缺字段 {field}"
    assert manifest["seed"] == 12345
    assert manifest["source"] == "local"
    # 形态分布：各形态计数齐备
    dist = manifest["form_distribution"]
    for form in ("超长单元格", "空事件经过", "空白科室", "重复事件编号", "同义写法"):
        assert form in dist, f"形态分布缺 {form}"
    # 每族出现次数覆盖 R1–R10
    per_family = dist["每族出现次数"]
    for rule_id in FACTOR_TEMPLATES:
        assert rule_id in per_family, f"族 {rule_id} 未出现"


def test_discipline_not_accuracy(tmp_path):
    out = tmp_path / "stress"
    manifest = generate(out, count=500, seed=1, source="local", no_network=False)
    assert "不参与" in manifest["discipline"] and "准确率" in manifest["discipline"]


# -- 模板库：每族 ≥6 种写法 + 四类负样本 + 未登记写法 ------------------------


def test_template_library_at_least_six_per_family():
    for rule_id, templates in FACTOR_TEMPLATES.items():
        assert len(templates) >= 6, f"{rule_id} 同义写法不足 6 种（{len(templates)}）"


def test_four_negative_templates_present():
    for neg_type in ("undecidable", "out_of_scope", "confusable", "dispute"):
        assert neg_type in NEGATIVE_TEMPLATES and NEGATIVE_TEMPLATES[neg_type], f"负样本 {neg_type} 缺模板"


def test_unregistered_synonyms_present():
    """任务点名的未登记写法（规则穷举不了、须模型抽）须在模板库出现。"""

    all_text = " ".join(FACTOR_TEMPLATES["R1"]) + " ".join(FACTOR_TEMPLATES["R10"])
    all_text += " ".join(t for ts in NEGATIVE_TEMPLATES.values() for t in ts)
    assert "漏挂腕带" in all_text or "腕带" in all_text
    assert "护栏未拉起" in all_text, "未登记写法「护栏未拉起」须覆盖"
    assert "通知家属未到位" in all_text, "未登记写法「通知家属未到位」须覆盖"


# -- 断网降级 ----------------------------------------------------------------


def test_public_source_degrades_offline(tmp_path):
    out = tmp_path / "degrade"
    manifest = generate(out, count=500, seed=20260901, source="public", no_network=True)
    assert manifest["source"] == "local_fallback", "断网 public 须降级本地"
    assert manifest["degraded_reason"], "降级原因须写明"
    assert manifest["count"] >= 500, "降级后仍须产出 ≥500 条"
    assert (out / "events.csv").is_file()


def test_auto_source_uses_local(tmp_path):
    out = tmp_path / "auto"
    manifest = generate(out, count=500, seed=20260901, source="auto", no_network=False)
    assert manifest["source"] == "local", "auto 默认本地模板库"


# -- GB18030 脏编码子集 ------------------------------------------------------


def test_gbk_subset_decodable(tmp_path):
    out = tmp_path / "stress"
    generate(out, count=500, seed=20260901, source="local", no_network=False)
    gbk_path = out / "events_gbk.csv"
    assert gbk_path.is_file()
    raw = gbk_path.read_bytes()
    text = raw.decode("gb18030")  # 整份按 GB18030 解得开
    csv.field_size_limit(100 * 1024 * 1024)  # 子集含超长单元格
    rows = list(csv.reader(text.splitlines()))
    assert len(rows) - 1 >= 50, "GBK 子集须有一定规模"
    assert rows[0] == ["事件编号", "发生科室", "上报日期", "事件经过"]


# -- A1 摄入鲁棒性（压力集喂进取数层不崩）------------------------------------


def test_a1_ingests_stress_set_without_crash(tmp_path):
    """把压力集目录交给 A1 CsvFileReader：超长/空经过/空白科室/重复编号都不崩。"""

    from nursing_incident_pattern.ingest.file_reader import CsvFileReader

    out = tmp_path / "stress"
    generate(out, count=500, seed=20260901, source="local", no_network=False)
    reader = CsvFileReader(batch_ref="stress")
    result = reader.read_batch(out, "stress")

    # 读到了事件（含超长行），不抛异常
    assert len(result.events) > 0
    # 超长单元格完整保留（> 131072 字符的行在）
    long_ones = [e for e in result.events if len(e.narrative) > 131072]
    assert long_ones, "超长单元格应被完整读入（field_size_limit 兜底）"
    # 空经过 → UNPARSABLE（不硬凑）
    empty = [e for e in result.events if e.ingest_status.value == "unparsable"]
    assert empty, "空事件经过应记 UNPARSABLE"
    # 空白科室 → dept_code 为空串的事件存在（不猜不并，下游标无法归属）
    blank_dept = [e for e in result.events if e.dept_code == ""]
    assert blank_dept, "空白科室形态应存在"


# -- 已落盘工件校验（tests/stress/ 的交付物）---------------------------------


def test_committed_stress_artifacts_exist():
    assert (STRESS_DIR / "events.csv").is_file(), "tests/stress/events.csv 须落盘"
    assert (STRESS_DIR / "manifest.json").is_file(), "tests/stress/manifest.json 须落盘"
    manifest = json.loads((STRESS_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["count"] >= 500
    assert manifest["seed"] == 20260901
    # manifest 记录的 sha256 与实际文件一致
    assert manifest["files"]["events.csv"]["sha256"] == _sha256(STRESS_DIR / "events.csv")


def test_stress_separate_from_gold():
    """压力集与金标准物理分开：两目录不互相包含。"""

    gold = PROJECT_DIR / "tests" / "gold"
    stress = PROJECT_DIR / "tests" / "stress"
    assert gold.is_dir() and stress.is_dir()
    # gold 里不得有压力集生成物，stress 里不得有金标准夹具
    assert not (stress / "cases.jsonl").exists()
    assert not (gold / "events.csv").exists()
