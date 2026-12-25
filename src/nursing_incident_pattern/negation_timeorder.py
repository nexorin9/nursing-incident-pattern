"""否定与时间序前置判定（M2 · 核心差异化 · Task 20）。

R2「护理级别未随病情动态调整」与 R9「诊疗活动未及时记入病历」属需模型
辅助的语义判定。本模块做**确定性前置判定**：先判 polarity（否定与否）
与 time_order（时间序），再判断是否命中口径；命中与否都把 polarity 与
time_order 记进证据结构，供后续判定算子（Task 30）与人工复核看得到
「为什么这么判」。

中文否定词表 + 时间序标记词表（确定性，不依赖模型）：

* polarity：`negated`（有否定词）/ `affirmed`（有肯定/完成词且无否定）/
  `ambiguous`（两者皆无——含糊表述，进待补证据，不硬判命中）；
* time_order：`delayed`（次日/隔日/才/补记…延迟或补救标记）/ `timely`
  （及时/立即/当时…）/ `ambiguous` / `none`。

「已补记」类补救表述：补记/补签/才记入 都是**延迟**标记——记录确实发
生了但**不及时**，R9 命中（hit=True），不当作「及时」放行。

判定路径 `judge_r2` / `judge_r9`：域词命中 + 前置判定共同决定
hit ∈ {True 命中, False 不命中, None 待补证据}。含糊表述（域内但无
明确否定/时间序标记）→ hit=None 进待补证据，**不硬判命中**（宁可拒判
不可误判，与 R10 拒判纪律同源）。

模型相对它的必要价值（research.md 1.9）：词表穷举不了全部同义否定与
时间序表达，R2/R9 的最终语义判定在 ModelGateway 接入后由模型复核；
本前置判定是确定性候选召回 + 可解释证据。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .chunking import split_sentences

#: 中文否定词表。
NEGATION_WORDS = ("未", "没有", "无", "否认", "未曾", "未予", "没", "不曾")

#: 肯定 / 完成词表（与否定词同现时以否定为准）。
AFFIRMATION_WORDS = ("已", "已经", "完成了", "及时", "立即")

#: 时间序延迟 / 补救标记词表（「已补记」类＝延迟，不是及时）。
TIME_DELAY_WORDS = ("次日", "隔日", "延迟", "超时", "才", "事后", "迟", "隔了", "补记", "补签", "补写")

#: 时间序及时标记词表。
TIME_TIMELY_WORDS = ("及时", "立即", "当时", "实时", "随做随记")

#: 被否定的延迟短语（「无延迟」「未超时」）——检测延迟标记前先剔除，
#: 避免「无延迟」里的「迟/延迟」误判成 delayed。
_NEGATED_DELAY_RE = re.compile(r"[无未沒有不](?:延迟|超时|延误)")

#: R2 域词（护理级别调整）。
R2_DOMAIN_WORDS = ("护理级别", "护理等级", "级别", "自理能力", "病情")

#: R9 域词（病历记录及时性）。
R9_DOMAIN_WORDS = ("病历", "记录", "记入", "书写", "转入")


@dataclass(frozen=True)
class PolarityTimeOrder:
    """否定与时间序前置判定结果（写进因素抽取证据结构）。"""

    polarity: str  # negated | affirmed | ambiguous
    time_order: str  # delayed | timely | ambiguous | none
    negation_hits: tuple[str, ...] = ()
    time_hits: tuple[str, ...] = ()
    evidence_sentence: str = ""


@dataclass(frozen=True)
class SemanticVerdict:
    """R2 / R9 语义判定路径结果。"""

    rule_id: str
    #: True 命中 / False 不命中 / None 待补证据（含糊，不硬判）。
    hit: bool | None
    polarity: str
    time_order: str
    evidence_sentence: str
    reason: str


def analyze_polarity_time_order(text: str) -> PolarityTimeOrder:
    """确定性前置判定：polarity + time_order + 命中词 + 证据句。"""

    text = text.strip()
    negation_hits = tuple(word for word in NEGATION_WORDS if word in text)
    affirmation_hits = tuple(word for word in AFFIRMATION_WORDS if word in text)
    # 延迟标记检测先剔除被否定的延迟短语（「无延迟」不算延迟）
    delay_scan = _NEGATED_DELAY_RE.sub("", text)
    delay_hits = tuple(word for word in TIME_DELAY_WORDS if word in delay_scan)
    timely_hits = tuple(word for word in TIME_TIMELY_WORDS if word in text)

    # polarity：否定词优先（「无人离岗」的「无」也是否定形态）；有否定→negated；
    # 无否定但有肯定→affirmed；皆无→ambiguous。
    if negation_hits:
        polarity = "negated"
    elif affirmation_hits:
        polarity = "affirmed"
    else:
        polarity = "ambiguous"

    # time_order：延迟/补救标记优先；其次及时；皆无→none（域内再判 ambiguous）。
    if delay_hits:
        time_order = "delayed"
    elif timely_hits:
        time_order = "timely"
    else:
        time_order = "none"

    return PolarityTimeOrder(
        polarity=polarity,
        time_order=time_order,
        negation_hits=negation_hits,
        time_hits=delay_hits + timely_hits,
        evidence_sentence=_key_sentence(text, negation_hits + delay_hits + timely_hits),
    )


def _key_sentence(text: str, markers: tuple[str, ...]) -> str:
    """返回含判定标记的第一句原文（证据句，逐字不改写）。"""

    for sentence in split_sentences(text):
        if any(marker in sentence.text for marker in markers):
            return sentence.text
    return text[:60]


def _domain_hit(text: str, domain_words: tuple[str, ...]) -> bool:
    return any(word in text for word in domain_words)


def judge_r2(narrative: str) -> SemanticVerdict:
    """R2 语义判定路径：护理级别域 + 否定前置判定 → 命中/不命中/待补证据。"""

    text = narrative.strip()
    pol_to = analyze_polarity_time_order(text)
    if not _domain_hit(text, R2_DOMAIN_WORDS):
        return SemanticVerdict("R2", None, pol_to.polarity, pol_to.time_order, "", "无 R2 域词（护理级别/病情/自理能力）")
    if pol_to.polarity == "negated":
        return SemanticVerdict(
            "R2", True, pol_to.polarity, pol_to.time_order, pol_to.evidence_sentence,
            "域内 + 否定（级别未随病情调整）→ 命中 R2",
        )
    if pol_to.polarity == "affirmed":
        return SemanticVerdict(
            "R2", False, pol_to.polarity, pol_to.time_order, pol_to.evidence_sentence,
            "域内 + 肯定（级别已调整）→ 不命中 R2",
        )
    return SemanticVerdict(
        "R2", None, pol_to.polarity, pol_to.time_order, pol_to.evidence_sentence,
        "域内但无明确否定/肯定标记 → 含糊，进待补证据，不硬判命中",
    )


def judge_r9(narrative: str) -> SemanticVerdict:
    """R9 语义判定路径：病历记录域 + 时间序前置判定 → 命中/不命中/待补证据。"""

    text = narrative.strip()
    pol_to = analyze_polarity_time_order(text)
    if not _domain_hit(text, R9_DOMAIN_WORDS):
        return SemanticVerdict("R9", None, pol_to.polarity, pol_to.time_order, "", "无 R9 域词（病历/记录/记入）")
    if pol_to.time_order == "delayed":
        return SemanticVerdict(
            "R9", True, pol_to.polarity, pol_to.time_order, pol_to.evidence_sentence,
            "域内 + 延迟/补救（隔日才补记）→ 记录不及时，命中 R9",
        )
    if pol_to.time_order == "timely":
        return SemanticVerdict(
            "R9", False, pol_to.polarity, pol_to.time_order, pol_to.evidence_sentence,
            "域内 + 及时 → 不命中 R9",
        )
    return SemanticVerdict(
        "R9", None, pol_to.polarity, pol_to.time_order, pol_to.evidence_sentence,
        "域内但无明确时间序标记 → 含糊，进待补证据，不硬判命中",
    )
