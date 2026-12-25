"""条款底表验收（Task 10 · 核心差异化 M5 底座）。

校验 R1–R10 十条齐备、字段完整、依据文件与文号一致、引用校验抛错；
corpus 官方全文可得时，逐条断言原文摘录是官方文本的逐字子串
（多条款摘录按「……」分段核对）。摘录不凭印象写：本仓的每条摘录都
经 `python cf_corpus.py --grep` 与官方全文核对（记录见 progress.txt）。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from nursing_incident_pattern.rules import BASIS_FILE, DOC_NUMBER, RULES, cite, get_rule

PROJECT_DIR = Path(__file__).resolve().parents[1]

#: 十条规则齐备（spec.md 第 5 节规则表）。
EXPECTED_RULE_IDS = {f"R{i}" for i in range(1, 11)}

#: 可判定性标注的合法取值。
VALID_DECIDABILITY = {
    "可判定",
    "需模型辅助",
    "部分不可判定（缺字段拒判）",
    "可判定（经验推断）",
}


def _corpus_text() -> str | None:
    """官方全文（解实体、去 HTML 标签、压空白）；文件不可得时返回 None。"""

    import html as html_module

    corpus_path = PROJECT_DIR.parent / BASIS_FILE  # domain/ 挂在轮次根
    if not corpus_path.is_file():
        return None
    raw = corpus_path.read_text(encoding="utf-8", errors="replace")
    text = html_module.unescape(re.sub(r"<[^>]+>", "", raw))
    return re.sub(r"\s+", "", text)


def test_all_ten_rules_present():
    assert set(RULES) == EXPECTED_RULE_IDS, f"条款表不齐：{set(RULES) ^ EXPECTED_RULE_IDS}"


def test_every_rule_has_complete_fields():
    for rule_id, rule in RULES.items():
        assert rule.rule_id == rule_id
        assert rule.name.strip(), f"{rule_id} 缺名称"
        assert rule.factor.strip(), f"{rule_id} 缺因素"
        assert rule.clause.strip(), f"{rule_id} 缺条款号"
        assert rule.excerpt.strip(), f"{rule_id} 缺原文摘录"
        assert rule.operator.strip(), f"{rule_id} 缺判定算子"
        assert rule.decidability in VALID_DECIDABILITY, (
            f"{rule_id} 可判定性标注非法：{rule.decidability}"
        )


def test_basis_file_and_doc_number_consistent():
    """R1–R9 的依据文件与文号一致；R10 标「经验推断」无明文条款。"""

    for rule_id in EXPECTED_RULE_IDS - {"R10"}:
        rule = RULES[rule_id]
        assert rule.basis_file == BASIS_FILE, f"{rule_id} 依据文件不一致"
        assert rule.doc_number == DOC_NUMBER, f"{rule_id} 文号不一致"
        assert "国卫医发" in rule.doc_number and "2018" in rule.doc_number

    r10 = RULES["R10"]
    assert r10.basis_file == "—" and r10.doc_number == "—", "R10 应标无明文条款"
    assert "经验推断" in r10.clause, "R10 条款号应注明经验推断"


def test_decidability_annotation_matches_spec():
    """可判定性三态与 spec.md 第 5 节规则表一致。"""

    expected = {
        "R1": "可判定",
        "R2": "需模型辅助",
        "R3": "可判定",
        "R4": "可判定",
        "R5": "部分不可判定（缺字段拒判）",
        "R6": "可判定",
        "R7": "可判定",
        "R8": "部分不可判定（缺字段拒判）",
        "R9": "需模型辅助",
        "R10": "可判定（经验推断）",
    }
    for rule_id, decidability in expected.items():
        assert RULES[rule_id].decidability == decidability, rule_id


def test_reference_validation_raises_on_unknown_id():
    """引用不存在的条款 ID 直接抛错，不静默产出无依据结论。"""

    with pytest.raises(KeyError):
        get_rule("R11")
    with pytest.raises(KeyError):
        get_rule("R0")
    with pytest.raises(KeyError):
        cite("R99")
    # 已收录的 ID 可取
    assert get_rule("R1").rule_id == "R1"
    assert cite("R7").startswith(DOC_NUMBER)


def test_excerpts_are_verbatim_substrings_of_official_text():
    """原文摘录逐字可回指官方全文（corpus 可得时；多条款按「……」分段）。"""

    corpus_text = _corpus_text()
    if corpus_text is None:
        pytest.skip("domain/corpus 官方全文在本环境不可得（发布仓无 domain/），跳过逐字核对")
    for rule_id, rule in RULES.items():
        if rule_id == "R10":
            continue  # 经验推断条目无官方原文
        parts = [part for part in rule.excerpt.split("……") if part.strip()]
        assert parts, f"{rule_id} 摘录为空"
        for part in parts:
            normalized = re.sub(r"\s+", "", part)
            assert normalized in corpus_text, f"{rule_id} 摘录与官方原文不符：{part[:30]}…"


def test_clause_numbers_reference_real_sections():
    """条款号指向 18 项核心制度里真实存在的节（护理相关六节 + 病历管理）。"""

    known_sections = (
        "四、分级护理制度",
        "五、值班和交接班制度",
        "七、急危重患者抢救制度",
        "十、查对制度",
        "十四、危急值报告制度",
        "十五、病历管理制度",
    )
    for rule_id, rule in RULES.items():
        if rule_id == "R10":
            continue
        assert any(section in rule.clause for section in known_sections), (
            f"{rule_id} 条款号 {rule.clause} 不在已知制度节内"
        )
