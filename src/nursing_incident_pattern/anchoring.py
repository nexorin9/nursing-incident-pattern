"""因素关键词召回 + 制度条款锚定（M5 的判定算子雏形）。

本模块把一条事件经过映射成「命中哪条制度条款 + 证据是哪句原文」。它只做
**确定性**判定——关键词族与要素存在性，不做语义推断；语义判定（R2 / R9）、
三态算子（R5 / R8 拒判）与要素缺失计数（R10 阈值）由后续任务补齐。

每个命中都带三样东西，缺一不可：

* `rule_id` —— 条款 ID，可在 `rules.py` 查到依据文件、文号、条款号与原文摘录；
* `evidence` —— 触发命中的原文句，供人工点回原文复核；
* `source_line` —— 该句在投递文件里的物理行号。

匹配不到任何条款的事件不会被静默丢弃，而是标「待确认」交人工判读。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import IncidentEvent, RuleHit, VerdictStatus
from .rules import R10, R1, R3, R4, R6, R7

#: 句末标点（中文优先，英文半角一并纳入）。
_SENTENCE_END = "。！？；!?;\n"


@dataclass(frozen=True)
class Sentence:
    """一句话及其在原文中的起始位置。"""

    text: str
    start: int


def split_sentences(text: str) -> list[Sentence]:
    """中文句子切分优先：按句末标点切，标点跟随前句保留。

    超长单句不额外切（长段落回落令牌滑窗由切分模块负责），此处只保证
    「证据句」始终是原文的一段连续片段，不改写原文。
    """

    sentences: list[Sentence] = []
    start = 0
    for index, char in enumerate(text):
        if char in _SENTENCE_END:
            chunk = text[start : index + 1].strip()
            if chunk:
                sentences.append(Sentence(chunk, start))
            start = index + 1
    tail = text[start:].strip()
    if tail:
        sentences.append(Sentence(tail, start))
    return sentences


def _evidence_for(text: str, pattern: str) -> str | None:
    """返回命中 `pattern` 的那一句原文（找不到返回 None）。"""

    match = re.search(pattern, text)
    if not match:
        return None
    for sentence in split_sentences(text):
        if re.search(pattern, sentence.text):
            return sentence.text
    return text[max(0, match.start() - 20) : match.end() + 20].strip()


# -- R1 身份查对方式 -------------------------------------------------------

_R1_BED_NO = r"(?:仅|只)(?:以|凭|按|用)床号|以床号(?:作为|代替|识别)|按床号(?:核对|识别)|凭床号|床号代替"
_R1_NO_DOUBLE_CHECK = r"未(?:核对|查对)(?:患者)?身份|未(?:使用|采用)(?:两种|二种)身份查对|未(?:使用|核对|查对)[^。；]{0,8}(?:姓名|腕带)"


def _detect_r1(text: str) -> list[tuple[str, str]]:
    for pattern in (_R1_BED_NO, _R1_NO_DOUBLE_CHECK):
        evidence = _evidence_for(text, pattern)
        if evidence:
            return [("身份查对方式", evidence)]
    return []


# -- R3 护理级别标识 -------------------------------------------------------

_R3_NEGATIVE = r"(?:未|没有|无|漏)[^。；]{0,8}(?:标识|标记|标明|标注|挂牌)"
_R3_IDENTIFIER_WORD = r"标识|标记|标明|标注|挂牌|床头卡"


def _detect_r3(text: str) -> list[tuple[str, str]]:
    if not re.search(r"护理级别|护理等级", text):
        return []
    evidence = _evidence_for(text, _R3_NEGATIVE)
    if evidence:
        return [("护理级别标识", evidence)]
    if re.search(_R3_IDENTIFIER_WORD, text):
        return []
    evidence = _evidence_for(text, r"护理级别|护理等级")
    return [("护理级别标识", evidence)] if evidence else []


# -- R4 交接班记录与签字 ---------------------------------------------------

_R4_NO_RECORD = r"(?:未|没有|无)(?:专册|书面|完整)[^。；]{0,4}记录|口头(?:交班|交接|交接班)|未(?:记录|登记)"
_R4_NO_SIGN = r"(?:未|没有|无|缺少)[^。；]{0,6}签字|未(?:双人|共同)签字|一人签字|单人签字"


def _detect_r4(text: str) -> list[tuple[str, str]]:
    if not re.search(r"交接班|交班", text):
        return []
    hits: list[tuple[str, str]] = []
    evidence = _evidence_for(text, _R4_NO_RECORD)
    if evidence:
        hits.append(("交接班记录", evidence))
    evidence = _evidence_for(text, _R4_NO_SIGN)
    if evidence:
        hits.append(("交接班签字", evidence))
    if hits:
        return hits
    has_record = bool(re.search(r"专册|书面记录|台账", text))
    has_sign = bool(re.search(r"签字|签名|签认", text))
    if has_record and has_sign:
        return []
    evidence = _evidence_for(text, r"交接班|交班")
    if not evidence:
        return []
    if not has_record:
        hits.append(("交接班记录", evidence))
    if not has_sign:
        hits.append(("交接班签字", evidence))
    return hits


# -- R6 值班离岗与通讯 -----------------------------------------------------

_R6_OFF_POST = r"擅自离岗|私自离岗|离岗外出|离开岗位|不在岗|未在岗|未在指定地点休息|值班期间外出"
_R6_COMM = r"通讯不畅|通讯中断|电话打不通|电话不通|联系不上|呼不通|未保持通讯畅通|无法联系"


def _detect_r6(text: str) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    evidence = _evidence_for(text, _R6_OFF_POST)
    if evidence:
        hits.append(("值班离岗", evidence))
    evidence = _evidence_for(text, _R6_COMM)
    if evidence:
        hits.append(("值班通讯", evidence))
    return hits


# -- R7 危急值双人核对与通知医师 ------------------------------------------

_R7_NO_DOUBLE = r"(?:未|未经|没有|无)(?:双人|两人)(?:核对|查对)|一人核对|(?<!双次)单人核对"
_R7_NOTIFY_NEG = r"未(?:及时)?(?:通知|联系|告知|上报|报告)[^。；]{0,6}(?:医师|医生|主任|上级|值班)|没有通知[^。；]{0,6}(?:医师|医生|主任)"
_R7_NOTIFY_OK = r"通知[^。；]{0,4}(?:医师|医生|主任)|联系[^。；]{0,4}(?:医师|医生|主任)|告知[^。；]{0,4}(?:医师|医生|主任)|报告[^。；]{0,4}(?:医师|医生|主任)|上报[^。；]{0,4}(?:医师|医生)"


def _detect_r7(text: str) -> list[tuple[str, str]]:
    if "危急值" not in text:
        return []
    hits: list[tuple[str, str]] = []
    if "单人双次" not in text:  # 夜间或紧急情况下的单人双次核对为制度允许情形
        evidence = _evidence_for(text, _R7_NO_DOUBLE)
        if evidence:
            hits.append(("危急值双人核对", evidence))
        elif not re.search(r"双人核对|双人查对|两人核对", text):
            evidence = _evidence_for(text, r"危急值")
            if evidence:
                hits.append(("危急值双人核对", evidence))
    evidence = _evidence_for(text, _R7_NOTIFY_NEG)
    if evidence:
        hits.append(("通知医师", evidence))
    elif not re.search(_R7_NOTIFY_OK, text):
        evidence = _evidence_for(text, r"危急值")
        if evidence:
            hits.append(("通知医师", evidence))
    return hits


#: 规则 ID → 检出器。
_DETECTORS = {
    R1.rule_id: _detect_r1,
    R3.rule_id: _detect_r3,
    R4.rule_id: _detect_r4,
    R6.rule_id: _detect_r6,
    R7.rule_id: _detect_r7,
}

#: 检出器 → 条款对象。
_RULE_OBJECTS = {R1.rule_id: R1, R3.rule_id: R3, R4.rule_id: R4, R6.rule_id: R6, R7.rule_id: R7}


def anchor_event(event: IncidentEvent) -> list[RuleHit]:
    """把一条事件经过锚定到制度条款。

    * 事件经过为空 → 拒判（R10，进待补证据清单）。
    * 命中多条 → 每条命中各出一行证据，事实与依据一一对应。
    * 一条都没命中 → 标「待确认」，不自动定性、不写回。
    """

    if event.ingest_status.value == "rejected":
        return []

    narrative = event.narrative.strip()
    if not narrative:
        return [
            RuleHit(
                batch_ref=event.batch_ref,
                incident_no=event.incident_no,
                dept_code=event.dept_code,
                reported_at=event.reported_at,
                rule_id=R10.rule_id,
                rule_name=R10.name,
                factor=R10.factor,
                evidence="",
                source_file=event.source_file,
                source_line=event.source_line,
                verdict_status=VerdictStatus.UNDECIDABLE,
                reject_reason="事件经过为空，无法归类，进待补证据清单",
            )
        ]

    hits: list[RuleHit] = []
    for rule_id, detector in _DETECTORS.items():
        rule = _RULE_OBJECTS[rule_id]
        for factor, evidence in detector(narrative):
            hits.append(
                RuleHit(
                    batch_ref=event.batch_ref,
                    incident_no=event.incident_no,
                    dept_code=event.dept_code,
                    reported_at=event.reported_at,
                    rule_id=rule.rule_id,
                    rule_name=rule.name,
                    factor=factor,
                    evidence=evidence,
                    source_file=event.source_file,
                    source_line=event.source_line,
                    verdict_status=VerdictStatus.MATCHED,
                )
            )

    if hits:
        return hits

    return [
        RuleHit(
            batch_ref=event.batch_ref,
            incident_no=event.incident_no,
            dept_code=event.dept_code,
            reported_at=event.reported_at,
            rule_id="",
            rule_name="待确认（未匹配到制度条款）",
            factor="",
            evidence=narrative[:60],
            source_file=event.source_file,
            source_line=event.source_line,
            verdict_status=VerdictStatus.NO_BASIS,
            reject_reason="未匹配到 R1–R9 任一条款，待人工判读，不自动定性、不写回",
        )
    ]


def anchor_events(events: list[IncidentEvent]) -> list[RuleHit]:
    """对一整批事件做锚定，输出扁平的判定列表。"""

    hits: list[RuleHit] = []
    for event in events:
        hits.extend(anchor_event(event))
    return hits
