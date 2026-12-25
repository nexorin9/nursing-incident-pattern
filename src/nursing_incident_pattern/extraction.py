"""因素抽取内核（M2 · 核心差异化）。

把事件经过切成文本单元（`chunking.py`），按**院内护理因素词表**抽取
「因素 + 要素 + 证据句 + 来源行号」，并计算要素缺失计数驱动 R10 的
「不可判定」。本模块是**确定性内核**：词表与要素模式全部对照条款
（国卫医发〔2018〕8 号）写定，不依赖模型；模型负责从未登记的同义写法
里抽因素（research.md 1.9），那条路径在 ModelGateway（Task 11）之后
经 `extraction_with_model` 汇接，业务层只依赖本模块的结构化 schema。

输出信号（`EventExtraction.signal`）四态，供判定算子（Task 30）消费：

* `asserted`      —— 命中至少一个因素条款（含 R2/R9 的确定性候选，
                     其可判定性标注为「需模型辅助」，语义复核在 Task 20）；
* `pending_only`  —— 只触发了 R5/R8 这类**依赖结构化字段**的条款且缺
                     字段 → 拒判进「待补证据」，不猜；
* `undecidable`   —— 事件经过为空 / 无因素域词 / 关键要素缺失率超阈值
                     （R10）→ 拒判进「待补证据」；
* `no_violation`  —— 提到了因素域但要素齐备、无违反 → 待确认候选
                     （Task 31 的「无依据即待确认」分支消费）。

防自证循环：金标准夹具（tests/gold/）冻结于本内核实现之前；本模块
**不得**回写 tests/gold/。要素模式若因样例反改，须在 progress.txt 留痕
「依据文件 + 文号 + 条款 + 修改理由」。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .chunking import TextChunk, split_sentences
from .models import IncidentEvent
from .negation_timeorder import analyze_polarity_time_order

#: R10 拒判阈值：触发域的关键要素缺失率超过它即判「不可判定」。
#: 经验推断口径（spec.md 第 5 节 R10 行），进待确认清单由护理部复核。
R10_MISSING_RATIO_THRESHOLD = 0.6


@dataclass(frozen=True)
class ElementSpec:
    """一个关键要素的判定模式。

    * `violation` 命中 → 该要素**缺失/违反**（条款要求的事没做到）；
    * `presence`  命中 → 该要素**在场**（条款要求的事做到了）；
    * 两者都不命中 → 该要素**未知**（计入缺失率分子）。
    """

    name: str
    violation: str | None = None
    presence: str | None = None


@dataclass(frozen=True)
class FactorDef:
    """一个因素（条款域）的词表与要素定义。"""

    factor: str
    rule_id: str
    domain_words: tuple[str, ...]
    elements: tuple[ElementSpec, ...]
    decidability: str  # 可判定 | 需模型辅助 | 部分不可判定
    #: 依赖结构化字段的条款（R5 住院级别 / R8 时间戳）：文件通道无字段，
    #: 命中触发词也只进「待补证据」，不产出判定。
    requires_fields: bool = False
    pending_trigger: str | None = None


@dataclass(frozen=True)
class FactorExtraction:
    """一个被违反的因素及其证据（结构化抽取结果）。"""

    rule_id: str
    factor: str
    elements_missing: tuple[str, ...]
    elements_present: tuple[str, ...]
    elements_unknown: tuple[str, ...]
    evidence_sentence: str
    evidence_start: int
    evidence_end: int
    decidability: str
    #: 否定与时间序前置判定（Task 20）：R2/R9 的语义判定信号，写进证据
    #: 结构供判定算子（Task 30）与人工复核消费；其余条款为空串。
    polarity: str = ""
    time_order: str = ""


@dataclass(frozen=True)
class PendingFactor:
    """依赖字段、本轮判不了的条款触发（进待补证据清单）。"""

    rule_id: str
    factor: str
    reason: str
    evidence_sentence: str


@dataclass(frozen=True)
class EventExtraction:
    """一条事件的完整抽取结果。"""

    incident_no: str
    batch_ref: str
    source_file: str
    source_line: int
    narrative: str
    factors: tuple[FactorExtraction, ...] = ()
    pending: tuple[PendingFactor, ...] = ()
    triggered_domains: tuple[str, ...] = ()
    missing_key_elements: tuple[tuple[str, str], ...] = ()
    missing_ratio: float = 0.0
    signal: str = "undecidable"
    undecidable_reason: str = ""


# ---------------------------------------------------------------------------
# 院内护理因素词表（对照 R1–R9 涉及的查对、护理级别、交接班、危急值、
# 值班、抢救、病历及时七类因素；模式串一律取自条款语义，不凭印象）
# ---------------------------------------------------------------------------

_R1 = FactorDef(
    factor="身份查对方式",
    rule_id="R1",
    domain_words=("查对", "身份", "腕带", "床号"),
    elements=(
        ElementSpec(
            name="身份查对",
            violation=(
                r"以床号|床号代替|凭床号|按床号|呼叫床号|"
                r"仅口头询问|未安排身份查对|未佩戴|未复挂|未查对腕带|腕带未"
            ),
            presence=(
                r"腕带[^。；]{0,8}(?:查对|核对|佩戴|已挂)|核对[^。；]{0,4}腕带|"
                r"姓名[^。；]{0,6}(?:查对|核对)|两种[^。；]{0,4}查对|"
                r"双人核对|查对身份"
            ),
        ),
    ),
    decidability="可判定",
)

_R2 = FactorDef(
    factor="护理级别调整",
    rule_id="R2",
    domain_words=("护理级别", "护理等级", "病情变化", "自理能力"),
    elements=(
        ElementSpec(
            name="护理级别动态调整",
            violation=(
                r"未[^。；]{0,10}调整|未复评|未上调|未下调|"
                r"仍沿用|沿用术前|原级别|原护理级别|未作调整|未根据[^。；]{0,8}调整"
            ),
            presence=r"已调整|已上调|已下调|动态调整|复评后|调整护理级别",
        ),
    ),
    decidability="需模型辅助",
)

_R3 = FactorDef(
    factor="护理级别标识",
    rule_id="R3",
    domain_words=("护理级别", "护理等级", "级别标识", "标识", "床头卡", "腕带"),
    elements=(
        ElementSpec(
            name="护理级别标识",
            violation=(
                r"未悬挂|未挂|未佩戴标识|未[^。；]{0,6}更换|未更新标识|未标注|标识不清|"
                r"标识不清楚|标识缺失|无标识|无[^。；]{0,8}标识|没[^。；]{0,8}标识|"
                r"级别未确定|标识与实际不符|未作任何标识|无任何[^。；]{0,6}标识"
            ),
            presence=r"标识悬挂清楚|标识清楚|已悬挂|已佩戴|标识齐全|级别已确定",
        ),
    ),
    decidability="可判定",
)

_R4 = FactorDef(
    factor="交接班记录与签字",
    rule_id="R4",
    domain_words=("交接班", "交班", "接班"),
    elements=(
        ElementSpec(
            name="交接班记录",
            violation=(
                r"未(?:专册|书面|完整)[^。；]{0,4}记录|口头(?:交班|交接|交代)|"
                r"仅作[^。；]{0,6}说明|未记录|无记录|缺记录|缺少记录|只有日期|"
                r"没有具体[^。；]{0,4}内容|未专册"
            ),
            presence=r"专册|书面记录|台账|已填写|记录完整",
        ),
        ElementSpec(
            name="交接班签字",
            violation=(
                r"未签字|无签字|无[^。；]{0,4}签字|缺少签字|仅[^。；]{0,8}签字|"
                r"只[^。；]{0,8}签字|单方签字|一人签字|未(?:双人|共同)签字|"
                r"未审核签字|双方均未签字"
            ),
            presence=r"签字确认|共同签字|双方签字|已签字|签字齐全",
        ),
    ),
    decidability="可判定",
)

_R5 = FactorDef(
    factor="急危重患者床旁交班",
    rule_id="R5",
    domain_words=("床旁交班", "急危重", "危重患者", "病重"),
    elements=(
        ElementSpec(name="住院级别字段", violation=None, presence=None),
        ElementSpec(name="床旁交班", violation=r"未床旁交班|未在床旁交接|未床旁交接", presence=r"床旁交班|床旁交接"),
    ),
    decidability="部分不可判定",
    requires_fields=True,
    pending_trigger=r"未床旁交班|未在床旁交接|未床旁交接",
)

_R6 = FactorDef(
    factor="值班离岗与通讯",
    rule_id="R6",
    domain_words=("值班", "离岗", "在岗", "通讯", "电话", "呼叫"),
    elements=(
        ElementSpec(
            name="值班在岗",
            violation=(
                r"擅自离岗|私自离岗|离岗外出|离岗未|脱岗|不在岗|未在岗|"
                r"睡岗|值班睡觉|在休息室睡觉|未履行[^。；]{0,6}职责|"
                r"未能履行[^。；]{0,6}职责|交接完成前离岗"
            ),
            presence=r"无人离岗|未离岗|在岗在位|履行值班职责",
        ),
        ElementSpec(
            name="值班通讯",
            violation=(
                r"通讯不畅|通讯中断|电话打不通|电话不通|无法接通|联系不上|呼不通|"
                r"无人接听|未保持通讯畅通|错过[^。；]{0,8}电话|调至静音"
            ),
            presence=r"通讯畅通|电话(?:保持)?畅通|可接通|保持畅通",
        ),
    ),
    decidability="可判定",
)

_R7 = FactorDef(
    factor="危急值双人核对与通知医师",
    rule_id="R7",
    domain_words=("危急值",),
    elements=(
        ElementSpec(
            name="危急值双人核对",
            violation=(
                r"未双人核对|未执行双人核对|无双人核对|仅[^。；]{0,3}单人|单人核对|"
                r"单人处理|一人核对|无第二人|未两人"
            ),
            presence=r"双人核对|双人查对|两人核对|双人复核|共同核对",
        ),
        ElementSpec(
            name="通知医师",
            violation=(
                r"未[^。；]{0,6}通知|未[^。；]{0,6}告知|未[^。；]{0,6}报告|"
                r"想起通知|次日[^。；]{0,4}通知|延迟通知|未及时|没有通知|"
                r"两小时后[^。；]{0,6}才"
            ),
            presence=(
                r"通知[^。；]{0,4}(?:医师|医生)|告知[^。；]{0,4}(?:医师|医生)|"
                r"报告[^。；]{0,4}(?:医师|医生)|联系[^。；]{0,4}(?:医师|医生)"
            ),
        ),
        ElementSpec(
            name="危急值接报记录",
            violation=r"未记录|无记录|无法追溯|没有[^。；]{0,8}记录",
            presence=r"准确记录|记录接报|已记录|复读",
        ),
    ),
    decidability="可判定",
)

_R8 = FactorDef(
    factor="抢救记录时效",
    rule_id="R8",
    domain_words=("抢救",),
    elements=(
        ElementSpec(name="抢救完成时间戳", violation=None, presence=None),
        ElementSpec(name="抢救记录时限", violation=r"记录[^。；]{0,6}延迟|书写延迟|超时|未按时", presence=r"6 小时内|及时记入"),
        ElementSpec(name="主持人签字", violation=r"未审核签字|未签字", presence=r"审核并签字|已签字"),
    ),
    decidability="部分不可判定",
    requires_fields=True,
    pending_trigger=r"延迟|超时|未按时|未审核签字|书写延迟",
)

_R9 = FactorDef(
    factor="病历记录及时性",
    rule_id="R9",
    domain_words=("病历", "执行记录", "执行签名", "护理记录", "诊疗记录"),
    elements=(
        ElementSpec(
            name="诊疗活动及时记入病历",
            violation=(
                r"补记|补签|隔日|仅[^。；]{0,8}后|延迟记入|未及时记入|"
                r"未及时记录|才记入|才转入|才补记|才写入|隔了[^。；]{0,6}才|迟记"
            ),
            presence=r"及时记入|及时书写|及时记录|按时完成记录",
        ),
    ),
    decidability="需模型辅助",
)

#: 条款表真源在 rules.py；本词表按 rule_id 与其对齐。
FACTOR_DEFS: tuple[FactorDef, ...] = (_R1, _R2, _R3, _R4, _R5, _R6, _R7, _R8, _R9)

_FACTOR_BY_RULE: dict[str, FactorDef] = {definition.rule_id: definition for definition in FACTOR_DEFS}


def get_factor_def(rule_id: str) -> FactorDef:
    """按条款 ID 取因素定义；ID 不存在抛错（与 rules.get_rule 同纪律）。"""

    try:
        return _FACTOR_BY_RULE[rule_id]
    except KeyError as exc:
        raise KeyError(f"未知条款 ID：{rule_id}；已收录：{sorted(_FACTOR_BY_RULE)}") from exc


# ---------------------------------------------------------------------------
# 抽取
# ---------------------------------------------------------------------------


def _evidence_for(narrative: str, pattern: str) -> tuple[str, int, int] | None:
    """返回命中 `pattern` 的第一句原文及其在 narrative 中的偏移。"""

    match = re.search(pattern, narrative)
    if not match:
        return None
    for chunk in split_sentences(narrative):
        if re.search(pattern, chunk.text):
            return chunk.text, chunk.start_char, chunk.end_char
    start = max(0, match.start() - 20)
    end = min(len(narrative), match.end() + 20)
    return narrative[start:end], start, end


def _factor_violations(definition: FactorDef, narrative: str) -> tuple[list[str], list[str], list[str]]:
    """返回 (缺失要素, 在场要素, 未知要素)。"""

    missing: list[str] = []
    present: list[str] = []
    unknown: list[str] = []
    for element in definition.elements:
        violated = bool(element.violation and re.search(element.violation, narrative))
        appeared = bool(element.presence and re.search(element.presence, narrative))
        if violated:
            missing.append(element.name)
        elif appeared:
            present.append(element.name)
        else:
            unknown.append(element.name)
    return missing, present, unknown


def _domain_hit(definition: FactorDef, narrative: str) -> bool:
    return any(word in narrative for word in definition.domain_words)


def extract_event(event: IncidentEvent) -> EventExtraction:
    """对一条事件做因素抽取（确定性内核）。

    只读 `event.narrative`，不改写原文；证据句一律是原文的连续片段。
    """

    narrative = event.narrative.strip()
    base = dict(
        incident_no=event.incident_no,
        batch_ref=event.batch_ref,
        source_file=event.source_file,
        source_line=event.source_line,
        narrative=event.narrative,
    )

    if not narrative:
        return EventExtraction(
            **base,
            signal="undecidable",
            undecidable_reason="事件经过为空，无法抽取因素（R10，进待补证据清单）",
            missing_ratio=1.0,
        )

    factors: list[FactorExtraction] = []
    pending: list[PendingFactor] = []
    triggered: list[FactorDef] = []

    for definition in FACTOR_DEFS:
        if not _domain_hit(definition, narrative):
            continue
        missing, present, unknown = _factor_violations(definition, narrative)

        if definition.requires_fields:
            # R5/R8：依赖结构化字段；触发词命中也只进待补证据，不产出判定
            if definition.pending_trigger and re.search(definition.pending_trigger, narrative):
                evidence = _evidence_for(narrative, definition.pending_trigger)
                pending.append(
                    PendingFactor(
                        rule_id=definition.rule_id,
                        factor=definition.factor,
                        reason=(
                            f"{definition.rule_id} 需结构化字段支撑"
                            "（住院级别 / 抢救时间戳），投递通道无字段，拒判进待补证据"
                        ),
                        evidence_sentence=evidence[0] if evidence else "",
                    )
                )
            else:
                triggered.append(definition)
            continue

        if missing:
            # 取第一个缺失要素的模式做证据句
            first_element = next(
                element for element in definition.elements if element.name == missing[0]
            )
            evidence = _evidence_for(narrative, first_element.violation or "")
            # R2/R9：否定与时间序前置判定写进证据结构（Task 20），供判定
            # 算子（Task 30）与人工复核看得到「为什么这么判」
            polarity = ""
            time_order = ""
            if definition.rule_id in ("R2", "R9"):
                pol_to = analyze_polarity_time_order(narrative)
                polarity = pol_to.polarity
                time_order = pol_to.time_order
            factors.append(
                FactorExtraction(
                    rule_id=definition.rule_id,
                    factor=definition.factor,
                    elements_missing=tuple(missing),
                    elements_present=tuple(present),
                    elements_unknown=tuple(unknown),
                    evidence_sentence=evidence[0] if evidence else "",
                    evidence_start=evidence[1] if evidence else 0,
                    evidence_end=evidence[2] if evidence else 0,
                    decidability=definition.decidability,
                    polarity=polarity,
                    time_order=time_order,
                )
            )
        else:
            triggered.append(definition)

    if factors:
        return EventExtraction(**base, factors=tuple(factors), pending=tuple(pending),
                               signal="asserted")

    if pending:
        return EventExtraction(
            **base,
            pending=tuple(pending),
            triggered_domains=tuple(
                definition.factor for definition in triggered
            ),
            signal="pending_only",
            undecidable_reason="；".join(item.reason for item in pending),
        )

    # 无违反：算触发域的关键要素缺失率，驱动 R10
    missing_elements: list[tuple[str, str]] = []
    total_elements = 0
    for definition in triggered:
        _missing, _present, unknown = _factor_violations(definition, narrative)
        total_elements += len(definition.elements)
        for element_name in unknown:
            missing_elements.append((definition.factor, element_name))

    if not triggered:
        return EventExtraction(
            **base,
            signal="undecidable",
            undecidable_reason="经过中无任何因素域词，信息不足（R10，进待补证据清单）",
            missing_ratio=1.0,
        )

    ratio = len(missing_elements) / total_elements if total_elements else 1.0
    if ratio > R10_MISSING_RATIO_THRESHOLD:
        return EventExtraction(
            **base,
            triggered_domains=tuple(definition.factor for definition in triggered),
            missing_key_elements=tuple(missing_elements),
            missing_ratio=ratio,
            signal="undecidable",
            undecidable_reason=(
                f"关键要素缺失率 {ratio:.0%} 超阈值 {R10_MISSING_RATIO_THRESHOLD:.0%}"
                "（R10，进待补证据清单）"
            ),
        )

    return EventExtraction(
        **base,
        triggered_domains=tuple(definition.factor for definition in triggered),
        missing_key_elements=tuple(missing_elements),
        missing_ratio=ratio,
        signal="no_violation",
    )


def extract_events(events: list[IncidentEvent]) -> list[EventExtraction]:
    """对一整批事件做因素抽取。"""

    return [extract_event(event) for event in events]
