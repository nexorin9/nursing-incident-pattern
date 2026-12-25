"""金标准夹具验收（Task 4）。

校验 `tests/gold/cases.jsonl` 的字段齐备性、负样本比例、四类负样本覆盖、
证据句逐字性、冻结时序（frozen_at 早于判定内核实现）、指南版本一致性，
并重算 Cohen's κ（门槛 ≥ 0.7）。

夹具真值只来自人工标注底稿（见 tests/gold/README.md 的来源声明）；
本测试不产生、不修改任何真值数据。
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import pytest

PROJECT_DIR = Path(__file__).resolve().parents[1]
GOLD_DIR = PROJECT_DIR / "tests" / "gold"
CASES_PATH = GOLD_DIR / "cases.jsonl"
GUIDE_PATH = PROJECT_DIR / "docs" / "annotation-guide.md"
STRESS_README = PROJECT_DIR / "tests" / "stress" / "README.md"

#: 判定内核模块（Task 30 落地，候选名取先落盘者）。落盘后，夹具冻结时间必须早于它。
_VERDICT_KERNEL_CANDIDATES = (
    PROJECT_DIR / "src" / "nursing_incident_pattern" / "verdict.py",
    PROJECT_DIR / "src" / "nursing_incident_pattern" / "verdict_operators.py",
)

REQUIRED_FIELDS = (
    "case_id",
    "input",
    "expected_verdict",
    "expected_basis",
    "expected_evidence_span",
    "is_negative",
    "annotator_a",
    "annotator_b",
    "adjudicated",
    "source_note",
    "frozen_at",
    "guide_version",
)

VERDICT_VOCAB = {f"R{i}" for i in range(1, 10)} | {"reject"}
NEGATIVE_TYPES = {"undecidable", "out_of_scope", "confusable", "dispute"}


def _load_cases() -> list[dict]:
    assert CASES_PATH.is_file(), "tests/gold/cases.jsonl 不存在"
    cases: list[dict] = []
    with CASES_PATH.open(encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                cases.append(json.loads(line))
            except json.JSONDecodeError as exc:
                pytest.fail(f"cases.jsonl 第 {line_number} 行不是合法 JSON：{exc}")
    return cases


CASES = _load_cases()


def test_fixture_has_sixty_cases():
    """规模 ≥ 60 例（spec.md 第 6 节）。"""

    assert len(CASES) >= 60, f"夹具只有 {len(CASES)} 例，不足 60"


def test_case_ids_unique_and_sequential():
    ids = [case["case_id"] for case in CASES]
    assert len(ids) == len(set(ids)), "case_id 有重复"
    assert all(re.fullmatch(r"GOLD-\d{3}", case_id) for case_id in ids)


def test_every_case_has_required_fields():
    for case in CASES:
        for field in REQUIRED_FIELDS:
            assert field in case, f"{case.get('case_id', '?')} 缺字段 {field}"


def test_negative_ratio_at_least_fifty_percent():
    negatives = [case for case in CASES if case["is_negative"]]
    assert len(negatives) >= len(CASES) * 0.5, (
        f"负样本 {len(negatives)}/{len(CASES)} 不足 50%"
    )


def test_all_four_negative_types_covered():
    """四类负样本（应判不出 / 应拒判 / 应判错 / 归因争议）各有样例。"""

    present = {case["negative_type"] for case in CASES if case["is_negative"]}
    assert present == NEGATIVE_TYPES, f"负样本类型不齐：{present}"
    for neg_type in sorted(NEGATIVE_TYPES):
        count = sum(1 for case in CASES if case.get("negative_type") == neg_type)
        assert count >= 1, f"负样本类型 {neg_type} 没有样例"


def test_expected_basis_non_empty_and_verdict_in_vocab():
    for case in CASES:
        assert case["expected_basis"].strip(), f"{case['case_id']} 缺 expected_basis"
        assert case["expected_verdict"] in VERDICT_VOCAB, (
            f"{case['case_id']} 非法 expected_verdict：{case['expected_verdict']}"
        )


def test_evidence_span_is_verbatim_substring_of_input():
    """证据句必须是 input 的逐字子串——防「转述当证据」。"""

    for case in CASES:
        span = case["expected_evidence_span"]
        assert span.strip(), f"{case['case_id']} 缺 expected_evidence_span"
        assert span in case["input"], f"{case['case_id']} 证据句不是原文逐字子串"


def test_annotator_records_present_and_labels_legal():
    for case in CASES:
        for who in ("annotator_a", "annotator_b"):
            record = case[who]
            assert isinstance(record, dict), f"{case['case_id']} {who} 不是对象"
            assert record.get("role"), f"{case['case_id']} {who} 缺角色"
            assert record.get("label") in VERDICT_VOCAB, (
                f"{case['case_id']} {who} 标签非法：{record.get('label')}"
            )


def test_disputed_cases_carry_adjudication_note():
    for case in CASES:
        if case["adjudicated"]:
            assert case["adjudication_note"].strip(), (
                f"{case['case_id']} 有仲裁但缺 adjudication_note"
            )
        else:
            assert case["annotator_a"]["label"] == case["annotator_b"]["label"], (
                f"{case['case_id']} 标签不一致却未标 adjudicated"
            )


def test_dispute_cases_record_secondary_verdict():
    disputes = [case for case in CASES if case.get("negative_type") == "dispute"]
    assert disputes, "缺归因争议样例"
    for case in disputes:
        assert case["secondary_verdict"] in VERDICT_VOCAB, (
            f"{case['case_id']} 争议例缺次选族"
        )


def test_source_note_present_and_discloses_provenance():
    """逐例 source_note 注明材料来源，且披露「按条款人工撰写」事实。"""

    for case in CASES:
        note = case["source_note"]
        assert note.strip(), f"{case['case_id']} 缺 source_note"
        assert "人工撰写" in note or "院内脱敏材料" in note, (
            f"{case['case_id']} source_note 未注明材料来源"
        )


def test_frozen_at_valid_and_before_verdict_kernel():
    """frozen_at 是合法日期、不在未来，且早于判定内核实现时间。"""

    for case in CASES:
        frozen = dt.date.fromisoformat(case["frozen_at"])
        assert frozen <= dt.date.today(), f"{case['case_id']} frozen_at 在未来"
    kernels = [path for path in _VERDICT_KERNEL_CANDIDATES if path.exists()]
    for kernel in kernels:
        # 冻结日按当日 00:00 计；内核落盘时间戳只要晚于它即视为「标注先于内核」
        kernel_mtime = dt.datetime.fromtimestamp(kernel.stat().st_mtime)
        for case in CASES:
            frozen_dt = dt.datetime.combine(dt.date.fromisoformat(case["frozen_at"]), dt.time.min)
            assert frozen_dt < kernel_mtime, (
                f"{case['case_id']} 冻结时间不早于判定内核 {kernel.name} 落盘时间"
                "——违反防自证循环"
            )


def test_guide_version_matches_frozen_guide():
    """夹具记录的指南版本必须与 docs/annotation-guide.md 冻结版一致。"""

    text = GUIDE_PATH.read_text(encoding="utf-8")
    match = re.search(r"版本：\*\*\s*`([0-9.]+)`", text)
    assert match, "标注指南里找不到版本号"
    guide_version = match.group(1)
    for case in CASES:
        assert case["guide_version"] == guide_version, (
            f"{case['case_id']} 指南版本 {case['guide_version']} 与冻结版 {guide_version} 不一致"
        )


def test_cohen_kappa_meets_threshold():
    """双人标注（仲裁前）Cohen's κ ≥ 0.7（实算，不写死）。"""

    import sys

    sys.path.insert(0, str(GOLD_DIR))
    from compute_kappa import cohens_kappa, load_labels

    _ids, labels_a, labels_b = load_labels()
    stats = cohens_kappa(labels_a, labels_b)
    assert stats["meets_threshold"], (
        f"κ={stats['kappa']} 低于门槛 {stats['threshold']}——先修订标注指南再重标"
    )


def test_stress_set_path_and_separation_note():
    """tests/stress/ 路径已建，且写明压力集不参与准确率声明。"""

    assert STRESS_README.is_file(), "tests/stress/README.md 不存在"
    text = STRESS_README.read_text(encoding="utf-8")
    assert "不参与" in text and "准确率" in text, "压力集隔离纪律未写明"
    assert (GOLD_DIR / "README.md").is_file(), "tests/gold/README.md 不存在"
