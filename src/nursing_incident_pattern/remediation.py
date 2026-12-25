"""整改建议初稿 + 条款依据挂载（M5 · 核心差异化 · Task 32）。

每个模式族输出一份《整改建议初稿》：由命中的制度条款推导整改动作
（**该做什么、谁负责、查哪条制度**），每条建议挂条款 ID + 依据文件 +
文号 + 原文摘录 + 所属模式族，措辞**限于「照制度应做到什么」**。

**安全边界（CLAUDE.md 强制）**：建议不得出现诊断或治疗建议、不得代签。
措辞边界检查 `check_wording_boundary`：生成文本命中诊断/治疗关键词即
**拦截并转人工**（建议标 `within_bounds=False` + `blocked_keyword`，不
自动使用）。本模块的模板库由开发侧按制度写定、全部在边界内，边界检查是
模型生成/人工编辑路径的兜底闸门。

**建议只作草稿**：须人工确认后才随报告写回（与 Task 12 状态机、Task 28
合并/拆分人工确认门同纪律）——机器不自动定性、不代签、不写回。

条款挂载真源：`rules.py` 条款底表（国卫医发〔2018〕8 号《医疗质量安全
核心制度要点》18 项），原文摘录逐字取自官方 corpus（Task 10 核对），
每条建议可点回条款原文（rule_id + excerpt + citation）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .rules import RULES

#: 诊断 / 治疗建议关键词（措辞边界检查命中即拦截转人工）。
#: 取短语级标记，避免与「照制度应做到什么」的合规措辞误伤
#: （如 R1「用药、输血前确认」、R9「诊疗活动记入」不在拦截列）。
DIAGNOSIS_TREATMENT_KEYWORDS: tuple[str, ...] = (
    "应诊断", "诊断为", "考虑诊断", "确诊为", "初步诊断",
    "治疗方案", "建议治疗", "应用药物", "调整药物", "更改剂量",
    "增加剂量", "减少剂量", "停药", "开具处方", "处方用药",
    "手术指征", "化疗方案", "放疗方案", "镇痛泵", "抗生素升级", "用药指导",
)


@dataclass(frozen=True)
class RemediationTemplate:
    """一个条款的整改动作草稿模板（该做什么 / 谁负责 / 查哪条制度）。"""

    rule_id: str
    action: str  # 该做什么（照制度应做到什么）
    responsible: str  # 谁负责
    clause_check: str  # 查哪条制度


#: 整改动作模板库：R1–R9 各自映射（措辞限于制度要求，无诊断/治疗建议）。
REMEDIATION_TEMPLATES: dict[str, RemediationTemplate] = {
    "R1": RemediationTemplate(
        "R1",
        "按制度以腕带加反问式核对等两种身份查对方式执行查对，给药、输血与操作前确认无误",
        "值班护士执行，护士长督查",
        "医疗质量安全核心制度要点（国卫医发〔2018〕8 号）查对制度条款",
    ),
    "R2": RemediationTemplate(
        "R2",
        "按制度动态评估患者病情与自理能力，及时调整并复评护理级别",
        "责任护士评估，护士长复核",
        "医疗质量安全核心制度要点（国卫医发〔2018〕8 号）分级护理制度条款",
    ),
    "R3": RemediationTemplate(
        "R3",
        "按制度在床头悬挂并更新护理级别标识，确保标识与实际级别相符",
        "值班护士悬挂，护士长核查",
        "医疗质量安全核心制度要点（国卫医发〔2018〕8 号）分级护理制度条款",
    ),
    "R4": RemediationTemplate(
        "R4",
        "按制度专册完成交接班记录，交接双方签字确认",
        "交班与接班护士共同签字，护士长审核",
        "医疗质量安全核心制度要点（国卫医发〔2018〕8 号）值班和交接班制度条款",
    ),
    "R5": RemediationTemplate(
        "R5",
        "按制度对急危重患者进行床旁交接，逐项核查医嘱、皮肤与管路",
        "交班与接班护士共同执行，护士长督查",
        "医疗质量安全核心制度要点（国卫医发〔2018〕8 号）急危重患者救治条款",
    ),
    "R6": RemediationTemplate(
        "R6",
        "按制度值班期间保持通讯畅通、在岗在位，离岗先行安排替班并完成交接",
        "值班护士遵守，护士长抽查",
        "医疗质量安全核心制度要点（国卫医发〔2018〕8 号）值班和交接班制度条款",
    ),
    "R7": RemediationTemplate(
        "R7",
        "按制度危急值接报后执行双人核对并复读确认，及时通知医师并准确记录",
        "接报护士双人核对，护士长追踪通知",
        "医疗质量安全核心制度要点（国卫医发〔2018〕8 号）危急值报告制度条款",
    ),
    "R8": RemediationTemplate(
        "R8",
        "按制度在抢救结束后及时完成抢救记录，送主持人审阅签字",
        "记录护士按时完成，护士长审核签字",
        "医疗质量安全核心制度要点（国卫医发〔2018〕8 号）病历书写制度条款",
    ),
    "R9": RemediationTemplate(
        "R9",
        "按制度及时记入诊疗与护理活动，不得延迟记入或事后补记",
        "值班护士及时记入，护士长核查",
        "医疗质量安全核心制度要点（国卫医发〔2018〕8 号）病历书写制度条款",
    ),
}


def check_wording_boundary(text: str) -> tuple[bool, str]:
    """措辞边界检查：命中诊断/治疗建议关键词即拦截。

    返回 (是否在边界内, 命中的拦截关键词)。边界内返回 (True, "")；
    命中返回 (False, 关键词)——调用方须拦截并转人工，不自动使用。
    """

    for keyword in DIAGNOSIS_TREATMENT_KEYWORDS:
        if keyword in text:
            return False, keyword
    return True, ""


@dataclass(frozen=True)
class RemediationSuggestion:
    """一条整改建议初稿（挂条款依据 + 措辞边界检查结果）。"""

    family_id: str  # 所属模式族
    rule_id: str  # 条款 ID（命中条款）
    action: str  # 该做什么
    responsible: str  # 谁负责
    clause_check: str  # 查哪条制度
    basis_file: str  # 依据文件
    doc_number: str  # 文号
    clause: str  # 条款号
    excerpt: str  # 原文摘录（逐字取自官方 corpus，可点回条款原文）
    citation: str  # 引用串（文号 + 条款号）
    within_bounds: bool = True  # 措辞边界检查通过
    blocked_keyword: str = ""  # 命中的越界关键词（拦截转人工）

    @property
    def text(self) -> str:
        """建议全文（措辞限于「照制度应做到什么」）。"""

        return (
            f"【整改建议初稿·待人工确认】{self.action}。"
            f"责任：{self.responsible}。查核制度：{self.clause_check}。"
            f"依据：{self.citation}（{self.basis_file}）。"
        )

    @property
    def requires_human_review(self) -> bool:
        """越界拦截 → 转人工（不自动使用）；所有建议本身是草稿须人工确认。"""

        return not self.within_bounds


class RemediationBuilder:
    """整改建议初稿构建器：模式族 → 条款 → 整改动作 + 条款挂载。"""

    def __init__(self, templates: dict[str, RemediationTemplate] | None = None) -> None:
        self._templates = dict(templates) if templates is not None else dict(REMEDIATION_TEMPLATES)

    def build(self, family_id: str, rule_id: str) -> RemediationSuggestion:
        """为一个模式族命中的条款构建整改建议（挂条款依据 + 边界检查）。"""

        if rule_id not in RULES:
            raise ValueError(f"未知条款 ID：{rule_id}（无条款依据可挂载）")
        template = self._templates.get(rule_id)
        if template is None:
            raise ValueError(
                f"条款 {rule_id} 无整改动作模板（模板库覆盖 R1–R9；"
                f"R10 为经验推断阈值规则，进待确认清单不产整改建议）"
            )
        rule = RULES[rule_id]
        composed = f"{template.action}。责任：{template.responsible}。查核制度：{template.clause_check}。"
        within_bounds, blocked_keyword = check_wording_boundary(composed)
        return RemediationSuggestion(
            family_id=family_id,
            rule_id=rule_id,
            action=template.action,
            responsible=template.responsible,
            clause_check=template.clause_check,
            basis_file=rule.basis_file,
            doc_number=rule.doc_number,
            clause=rule.clause,
            excerpt=rule.excerpt,
            citation=rule.citation,
            within_bounds=within_bounds,
            blocked_keyword=blocked_keyword,
        )

    def build_for_family(
        self, family_id: str, rule_ids: Sequence[str]
    ) -> list[RemediationSuggestion]:
        """为模式族命中的多个条款逐条构建整改建议。"""

        return [self.build(family_id, rule_id) for rule_id in rule_ids]
