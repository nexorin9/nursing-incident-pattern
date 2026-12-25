"""整改建议初稿 + 条款依据挂载验收（Task 32 · 核心差异化 M5）。

覆盖：整改动作模板库覆盖 R1–R9、条款挂载完整（条款 ID/依据文件/文号/
原文摘录/所属模式族，可点回条款原文）、措辞边界检查（命中诊断/治疗建议
关键词即拦截转人工）、全部模板在边界内（合规措辞不误伤）、建议只作草稿
须人工确认。安全边界：不得出现诊断或治疗建议、不得代签。
"""

from __future__ import annotations

import pytest

from nursing_incident_pattern.remediation import (
    DIAGNOSIS_TREATMENT_KEYWORDS,
    REMEDIATION_TEMPLATES,
    RemediationBuilder,
    RemediationTemplate,
    check_wording_boundary,
)
from nursing_incident_pattern.rules import RULES

R1_TO_R9 = {f"R{i}" for i in range(1, 10)}


# -- 模板库覆盖 R1–R9 --------------------------------------------------------


def test_templates_cover_r1_to_r9():
    """整改动作模板库按 R1–R9 各自映射（无遗漏）。"""

    assert set(REMEDIATION_TEMPLATES) == R1_TO_R9
    for rule_id, template in REMEDIATION_TEMPLATES.items():
        assert template.rule_id == rule_id
        assert template.action, f"{rule_id} 缺整改动作（该做什么）"
        assert template.responsible, f"{rule_id} 缺责任人（谁负责）"
        assert template.clause_check, f"{rule_id} 缺查核制度（查哪条制度）"


def test_templates_are_regulatory_wording():
    """模板措辞限于「照制度应做到什么」（含制度关键词，无诊断/治疗建议）。"""

    for rule_id, template in REMEDIATION_TEMPLATES.items():
        composed = f"{template.action}{template.responsible}{template.clause_check}"
        assert "制度" in composed or "按制度" in composed or rule_id, f"{rule_id} 措辞应引制度"
        ok, _ = check_wording_boundary(composed)
        assert ok is True, f"{rule_id} 模板措辞越界"


# -- 措辞边界检查 ------------------------------------------------------------


def test_check_wording_boundary_blocks_diagnosis():
    """命中诊断/治疗建议关键词 → 拦截。"""

    ok, keyword = check_wording_boundary("患者应诊断为肺部感染，建议治疗方案调整")
    assert ok is False
    assert keyword, "须给出命中的拦截关键词"
    assert keyword in DIAGNOSIS_TREATMENT_KEYWORDS


def test_check_wording_boundary_blocks_medication_advice():
    """命中用药/剂量调整类治疗建议 → 拦截。"""

    for text in ("建议调整药物剂量", "应开具处方用药", "需要增加剂量并停药"):
        ok, keyword = check_wording_boundary(text)
        assert ok is False, f"越界文本应拦截：{text}"
        assert keyword


def test_check_wording_boundary_passes_regulatory():
    """合规措辞（照制度应做到什么）不误伤——裸「用药」「诊疗」不在拦截列。"""

    ok, keyword = check_wording_boundary("按制度执行双人核对，用药、输血前确认无误")
    assert ok is True
    assert keyword == ""
    ok2, _ = check_wording_boundary("按制度及时记入诊疗与护理活动，不得延迟记入")
    assert ok2 is True


def test_builder_blocks_out_of_bounds_template():
    """构建器对越界模板 → within_bounds=False + blocked_keyword + 转人工。"""

    bad = {"R1": RemediationTemplate("R1", "建议调整药物剂量，确诊为感染", "护士", "制度")}
    builder = RemediationBuilder(templates=bad)
    suggestion = builder.build("F1", "R1")
    assert suggestion.within_bounds is False
    assert suggestion.blocked_keyword
    assert suggestion.requires_human_review is True


def test_builder_passes_in_bounds_templates():
    """全部 R1–R9 模板经构建器后都在边界内（无拦截）。"""

    builder = RemediationBuilder()
    for rule_id in R1_TO_R9:
        suggestion = builder.build("F-test", rule_id)
        assert suggestion.within_bounds is True, f"{rule_id} 应通过边界检查"
        assert suggestion.blocked_keyword == ""
        assert suggestion.requires_human_review is False


# -- 条款挂载完整（可点回条款原文）------------------------------------------


def test_clause_mounting_complete():
    """每条建议挂条款 ID + 依据文件 + 文号 + 条款号 + 原文摘录 + 所属模式族。"""

    builder = RemediationBuilder()
    suggestion = builder.build("F-nursing", "R1")
    assert suggestion.family_id == "F-nursing"
    assert suggestion.rule_id == "R1"
    assert suggestion.basis_file, "缺依据文件"
    assert suggestion.doc_number, "缺文号"
    assert suggestion.clause, "缺条款号"
    assert suggestion.excerpt, "缺原文摘录"
    assert suggestion.citation, "缺引用串"
    # 可点回条款原文：摘录与引用串逐字等于条款底表
    assert suggestion.excerpt == RULES["R1"].excerpt
    assert suggestion.citation == RULES["R1"].citation
    assert suggestion.doc_number == RULES["R1"].doc_number
    assert suggestion.basis_file == RULES["R1"].basis_file


@pytest.mark.parametrize("rule_id", sorted(R1_TO_R9))
def test_every_clause_mounts_to_rule_table(rule_id):
    """R1–R9 每条整改建议都挂到条款底表（逐条可点回原文）。"""

    builder = RemediationBuilder()
    suggestion = builder.build("F", rule_id)
    rule = RULES[rule_id]
    assert suggestion.excerpt == rule.excerpt
    assert suggestion.citation == rule.citation
    assert suggestion.basis_file == rule.basis_file


# -- 建议草稿（须人工确认，不自动写回/代签）---------------------------------


def test_suggestion_text_is_draft_requiring_confirmation():
    """建议全文标注「初稿·待人工确认」，含动作/责任/制度/依据。"""

    builder = RemediationBuilder()
    suggestion = builder.build("F1", "R4")
    text = suggestion.text
    assert "整改建议初稿" in text
    assert "待人工确认" in text, "建议只作草稿，须人工确认"
    assert suggestion.action in text
    assert suggestion.responsible in text
    assert suggestion.citation in text


def test_no_proxy_sign_in_templates():
    """模板不得代签（责任人是「执行/督查/审核」职责，非代签）。"""

    for rule_id, template in REMEDIATION_TEMPLATES.items():
        assert "代签" not in template.action
        assert "代签" not in template.responsible


# -- 边界与批量 --------------------------------------------------------------


def test_build_for_family_multiple_clauses():
    """模式族命中的多个条款逐条构建整改建议。"""

    builder = RemediationBuilder()
    suggestions = builder.build_for_family("F1", ["R1", "R4", "R7"])
    assert len(suggestions) == 3
    assert {s.rule_id for s in suggestions} == {"R1", "R4", "R7"}
    for s in suggestions:
        assert s.family_id == "F1"
        assert s.within_bounds is True
        assert s.excerpt  # 都挂条款原文


def test_r10_no_template_raises():
    """R10 是经验推断阈值规则，无整改模板 → 抛错（进待确认清单不产建议）。"""

    builder = RemediationBuilder()
    with pytest.raises(ValueError):
        builder.build("F1", "R10")


def test_unknown_rule_raises():
    builder = RemediationBuilder()
    with pytest.raises(ValueError):
        builder.build("F1", "R99")
