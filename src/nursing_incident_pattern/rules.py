"""制度条款底表（M5）。

每条条款一个 ID，携带「依据文件 + 文号 + 条款号 + 原文摘录 + 判定算子 +
可判定性」。原文摘录一律取自官方文件全文，不凭印象改写：

    `domain/corpus/records/core_systems_18_医疗质量安全核心制度要点18项全文.html`
    文号：国卫医发〔2018〕8 号 《医疗质量安全核心制度要点》（18 项）

十条规则（R1–R10）齐备。摘录经 `python cf_corpus.py --grep` 逐条核对
官方原文（核对记录见 progress.txt Task 10）；`tests/test_rules.py` 在
corpus 文件可得时还会断言每条摘录是官方全文的逐字子串。

可判定性三态（spec.md 第 5 节）：

* **可判定**：R1 / R3 / R4 / R6 / R7 —— 确定性要素与运算；
* **需模型辅助**：R2 / R9 —— 语义否定与时间序（Task 20 前置判定 +
  ModelGateway 复核）；
* **部分不可判定**：R5 / R8 —— 依赖结构化字段（住院级别 / 时间戳），
  缺字段一律**拒判**进待补证据，不猜；
* R10 标「经验推断」（无明文条款），按 spec 进待确认清单。
"""

from __future__ import annotations

from dataclasses import dataclass

#: 条款底表的统一依据文件（相对仓库根的路径）。
BASIS_FILE = "domain/corpus/records/core_systems_18_医疗质量安全核心制度要点18项全文.html"

#: 统一文号。
DOC_NUMBER = "国卫医发〔2018〕8 号"


@dataclass(frozen=True)
class Rule:
    """一条制度条款及其判定口径。"""

    rule_id: str
    name: str
    factor: str
    clause: str
    excerpt: str
    operator: str
    decidability: str
    basis_file: str = BASIS_FILE
    doc_number: str = DOC_NUMBER

    @property
    def citation(self) -> str:
        """人读的引用串：文号 + 条款号。"""

        return f"{self.doc_number} {self.clause}"


R1 = Rule(
    rule_id="R1",
    name="身份查对缺失 / 以床号代替标识",
    factor="身份查对方式",
    clause="十、查对制度（二）2",
    excerpt=(
        "每项医疗行为都必须查对患者身份。应当至少使用两种身份查对方式，"
        "严禁将床号作为身份查对的标识。为无名患者进行诊疗活动时，须双人核对。"
    ),
    operator="关键词族召回「以床号代替标识」或「未使用两种身份查对方式」",
    decidability="可判定",
)

R3 = Rule(
    rule_id="R3",
    name="护理级别未明确标识",
    factor="护理级别标识",
    clause="四、分级护理制度（二）4",
    excerpt="患者护理级别应当明确标识。",
    operator="因素「护理级别标识」缺失（提到护理级别但无标识类表述即命中）",
    decidability="可判定",
)

R2 = Rule(
    rule_id="R2",
    name="护理级别未随病情动态调整",
    factor="护理级别调整",
    clause="四、分级护理制度（二）3",
    excerpt="医护人员应当根据患者病情和（或）自理能力变化动态调整护理级别。",
    operator=(
        "因素「护理级别调整」+ 语义否定判定（未调整/未复评/未上调/仍沿用/原级别…）；"
        "确定性词表只做候选召回，否定与时间序的最终判定需模型辅助（Task 20）"
    ),
    decidability="需模型辅助",
)

R4 = Rule(
    rule_id="R4",
    name="交接班未专册记录 / 未双人签字",
    factor="交接班记录与签字",
    clause="五、值班和交接班制度（二）8",
    excerpt="交接班内容应当专册记录，并由交班人员和接班人员共同签字确认。",
    operator="因素「交接班记录」与「签字」两要素，缺一即命中",
    decidability="可判定",
)

R5 = Rule(
    rule_id="R5",
    name="急危重患者未床旁交班",
    factor="急危重患者床旁交班",
    clause="五、值班和交接班制度（二）6",
    excerpt="四级手术患者手术当日和急危重患者必须床旁交班。",
    operator=(
        "需患者住院级别结构化字段支撑；投递文件通道无字段时一律拒判进待补证据，"
        "不凭经过中「危重」字样猜（Task 30 拒判路径）"
    ),
    decidability="部分不可判定（缺字段拒判）",
)

R6 = Rule(
    rule_id="R6",
    name="值班人员擅自离岗 / 通讯不畅",
    factor="值班离岗与通讯",
    clause="五、值班和交接班制度（二）4、5",
    excerpt=(
        "当值人员不得擅自离岗，休息时应当在指定的地点休息。"
        "……各级值班人员应当确保通讯畅通。"
    ),
    operator="因素「离岗」「通讯」任一命中",
    decidability="可判定",
)

R7 = Rule(
    rule_id="R7",
    name="危急值未双人核对 / 未及时通知医师",
    factor="危急值双人核对与通知医师",
    clause="十四、危急值报告制度（二）3、5",
    excerpt=(
        "出现危急值时，出具检查、检验结果报告的部门报出前，应当双人核对并签字确认，"
        "夜间或紧急情况下可单人双次核对。……临床科室任何接收到危急值信息的人员应当"
        "准确记录、复读、确认危急值结果，并立即通知相关医师。"
    ),
    operator="因素「危急值」+「双人核对」「通知医师」两要素，缺一即命中",
    decidability="可判定",
)

R8 = Rule(
    rule_id="R8",
    name="抢救记录超时 / 主持人未签字",
    factor="抢救记录时效",
    clause="七、急危重患者抢救制度（二）4",
    excerpt="抢救完成后6小时内应当将抢救记录记入病历，记录时间应具体到分钟，主持抢救的人员应当审核并签字。",
    operator=(
        "需抢救完成时间戳与记录时间戳的差值 > 6 小时；缺时间戳字段一律拒判进待补证据"
        "（Task 30 拒判路径）"
    ),
    decidability="部分不可判定（缺字段拒判）",
)

R9 = Rule(
    rule_id="R9",
    name="诊疗活动未及时记入病历",
    factor="病历记录及时性",
    clause="五、值班和交接班制度（二）7；十五、病历管理制度（二）2",
    excerpt=(
        "值班期间所有的诊疗活动必须及时记入病历。"
        "……医疗机构病历书写应当做到客观、真实、准确、及时、完整、规范，"
        "并明确病历书写的格式、内容和时限。"
    ),
    operator=(
        "语义判定：执行/处置/评估完成后隔时段补记（补记/补签/隔日/才记入…）；"
        "确定性词表做候选召回，否定与时间序的最终判定需模型辅助（Task 20）"
    ),
    decidability="需模型辅助",
)

R10 = Rule(
    rule_id="R10",
    name="事件经过信息不足，不可归类",
    factor="要素缺失计数",
    clause="经验推断（无明文条款）",
    excerpt=(
        "关键要素缺失率超阈值即判为不可归类；本条为经验推断，不作为硬规则，"
        "进待确认清单由护理部按院内口径复核。"
    ),
    operator="事件经过为空或关键要素缺失率超阈值 → 拒判，进待补证据清单",
    decidability="可判定（经验推断）",
    basis_file="—",
    doc_number="—",
)

#: 条款表真源：规则 ID → 条款（R1–R10 十条齐备）。
RULES: dict[str, Rule] = {
    rule.rule_id: rule
    for rule in (R1, R2, R3, R4, R5, R6, R7, R8, R9, R10)
}


def get_rule(rule_id: str) -> Rule:
    """按条款 ID 取条款；ID 不存在直接抛错，避免静默产出无依据的结论。"""

    try:
        return RULES[rule_id]
    except KeyError as exc:  # pragma: no cover - 调用方传入未知 ID
        raise KeyError(f"未知条款 ID：{rule_id}；已收录：{sorted(RULES)}") from exc


def cite(rule_id: str) -> str:
    """返回条款的人读引用串。"""

    rule = get_rule(rule_id)
    return f"{rule.citation}：{rule.excerpt}"
