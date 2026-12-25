"""脱敏扫描：入库前 + 写回前各扫一次，命中整条拒收并计数（M6 · Task 40）。

只吃**脱敏事件经过**：入库前扫描姓名 / 住院号 / 床号 / 身份证样式串，
写回前再扫一次；**命中即整条拒收并计数**（不是打码后继续用），拒收条数
进批次元数据与「不可解析清单」。`incident_no` 仅作院内关联键，不视为可
识别明细（不扫）。

四类模式一律**关键词/结构锚定**（含全角数字与常见书写变体），避免误杀
脱敏临床表述：

* **身份证样式**：18 位（地址码+出生日期+顺序+校验位，含全角归一）或
  15 位旧式——结构化强，几乎不误报；
* **住院号样式**：`住院号/病案号/门诊号/MRN` + 可选冒号 + 5 位以上字母
  数字串——关键词锚定（裸「姓名」式误报规避）；
* **床号样式**：`床号/床位号` + 冒号 + 值，或 `N床-M床` 床室组合——**不
  匹配裸「3床」**（金标准 R1 例「以床号『3床』呼叫患者」是临床表述，
  非可识别明细，不误杀）；
* **姓名样式**：`姓名/患者姓名/病人姓名` + 冒号 + 2–4 汉字——关键词锚定
  （「腕带与姓名两种查对方式」无冒号，不误杀）；裸姓名识别需 NER，属
  模型辅助路径，确定性扫描器不硬猜。

入库路径 `sanitize_event` / `sanitize_batch`：命中整条拒收
（`ingest_status=rejected` + `reject_reason`），不截断后继续处理；拒收
计数与清单供批次元数据与不可解析清单。写回路径 `scan_writeback_body` +
`WritebackCoordinator` 出站前二次扫描：命中阻断写回并落 rejected。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from typing import Sequence

from .models import IncidentEvent, IngestStatus

#: 身份证样式（18 位结构化：地址码+出生年+月+日+顺序+校验位；含全角归一后）。
_ID_CARD_18 = re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")
#: 身份证样式（15 位旧式）。
_ID_CARD_15 = re.compile(r"(?<!\d)[1-9]\d{5}\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}(?!\d)")
#: 住院号样式（关键词锚定 + 5 位以上字母数字）。
_ADMISSION_NO = re.compile(r"(?:住院号|病案号|门诊号|住院病例号|MRN|mrn)\s*[:：]?\s*[A-Za-z0-9]{5,}")
#: 床号样式（床号/床位号 + 冒号 + 值，或 N床-M床 床室组合；不匹配裸「N床」）。
_BED_NO = re.compile(r"(?:床号|床位号)\s*[:：]\s*[0-9０-９A-Za-z]+|[0-9０-９]+\s*床\s*[-–—/]\s*[0-9０-９]+")
#: 姓名样式（姓名/患者姓名/病人姓名 + 冒号 + 2–4 汉字；关键词锚定）。
_NAME = re.compile(r"(?:姓名|患者姓名|病人姓名)\s*[:：]\s*[\u4e00-\u9fa5]{2,4}")

#: 四类模式注册表（category → 编译模式）。
PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "id_card": _ID_CARD_18,
    "admission_no": _ADMISSION_NO,
    "bed_no": _BED_NO,
    "name": _NAME,
}

#: 类别中文名（拒收原因用）。
CATEGORY_LABELS = {
    "id_card": "身份证样式串",
    "admission_no": "住院号样式串",
    "bed_no": "床号样式串",
    "name": "姓名样式串",
}


@dataclass(frozen=True)
class PiiHit:
    """一条命中（类别 + 脱敏预览 + 位置）。预览只留首字符，不泄漏完整 PII。"""

    category: str  # id_card | admission_no | bed_no | name
    preview: str  # 脱敏预览（首字符 + ***）
    start: int
    end: int


def normalize_fullwidth(text: str) -> str:
    """全角 → 半角归一（NFKC），让全角数字/冒号变体也被结构化模式捕获。"""

    return unicodedata.normalize("NFKC", text)


def _preview(matched: str) -> str:
    """脱敏预览：只留首字符 + ***（不在结果/日志泄漏完整 PII）。"""

    return (matched[:1] + "***") if matched else "***"


def scan_pii(text: str) -> list[PiiHit]:
    """扫描四类可识别信息（全角归一后匹配）。返回命中清单（脱敏预览）。"""

    if not text:
        return []
    normalized = normalize_fullwidth(text)
    hits: list[PiiHit] = []
    for category, pattern in PII_PATTERNS.items():
        for match in pattern.finditer(normalized):
            hits.append(
                PiiHit(
                    category=category,
                    preview=_preview(match.group(0)),
                    start=match.start(),
                    end=match.end(),
                )
            )
    # 18 位身份证已覆盖 15 位的扩展情形；去重同位置重复类别（id_card 双模式）
    seen: set[tuple[str, int]] = set()
    unique: list[PiiHit] = []
    for hit in hits:
        key = (hit.category, hit.start)
        if key not in seen:
            seen.add(key)
            unique.append(hit)
    return unique


@dataclass(frozen=True)
class SanitizeResult:
    """扫描结果：是否命中 + 命中清单 + 拒收原因（按类别计数，不含明文 PII）。"""

    has_pii: bool
    hits: tuple[PiiHit, ...]
    reject_reason: str

    @property
    def category_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for hit in self.hits:
            counts[hit.category] = counts.get(hit.category, 0) + 1
        return counts


def scan_text(text: str) -> SanitizeResult:
    """扫描一段文本，出脱敏结果（命中整条拒收的依据）。"""

    hits = scan_pii(text)
    if not hits:
        return SanitizeResult(has_pii=False, hits=(), reject_reason="")
    counts: dict[str, int] = {}
    for hit in hits:
        counts[hit.category] = counts.get(hit.category, 0) + 1
    detail = "、".join(f"{CATEGORY_LABELS[c]} ×{n}" for c, n in sorted(counts.items()))
    return SanitizeResult(
        has_pii=True,
        hits=tuple(hits),
        reject_reason=f"脱敏扫描命中：{detail}（整条拒收，不打码继续用）",
    )


# -- 入库路径接入 ------------------------------------------------------------


def sanitize_event(event: IncidentEvent) -> IncidentEvent:
    """入库路径钩子：扫描事件经过，命中整条拒收（不截断后继续处理）。

    `incident_no` 仅作院内关联键，不扫；只扫 `narrative`（事件经过）。
    """

    result = scan_text(event.narrative)
    if result.has_pii:
        return replace(
            event,
            ingest_status=IngestStatus.REJECTED,
            reject_reason=result.reject_reason,
        )
    return event


@dataclass(frozen=True)
class BatchSanitizeResult:
    """整批脱敏扫描结果：拒收计数 + 不可解析清单条目（进批次元数据）。"""

    rejected_count: int
    rejected_entries: tuple[dict, ...]  # 不可解析清单条目（incident_no + 类别计数，无明文 PII）
    scanned: int


def sanitize_batch(events: Sequence[IncidentEvent]) -> BatchSanitizeResult:
    """入库路径：整批扫描，命中整条拒收并计数（供批次元数据与不可解析清单）。"""

    rejected = 0
    entries: list[dict] = []
    for event in events:
        result = scan_text(event.narrative)
        if result.has_pii:
            rejected += 1
            entries.append(
                {
                    "incident_no": event.incident_no,
                    "categories": sorted(result.category_counts),
                    "reject_reason": result.reject_reason,
                }
            )
    return BatchSanitizeResult(
        rejected_count=rejected,
        rejected_entries=tuple(entries),
        scanned=len(events),
    )


# -- 写回路径接入 ------------------------------------------------------------


def scan_writeback_body(body: dict) -> SanitizeResult:
    """写回路径：出站前二次扫描请求体（证据句 + 模式族名），命中阻断写回。

    扫描 spec 2.3 body 的 `evidence_rows[].evidence_sentence` 与
    `pattern_name`——这些字段会出站写到院外质控端，必须脱敏。
    """

    texts: list[str] = []
    pattern_name = body.get("pattern_name")
    if isinstance(pattern_name, str):
        texts.append(pattern_name)
    evidence_rows = body.get("evidence_rows")
    if isinstance(evidence_rows, list):
        for row in evidence_rows:
            if isinstance(row, dict):
                sentence = row.get("evidence_sentence")
                if isinstance(sentence, str):
                    texts.append(sentence)
    combined = " ".join(texts)
    return scan_text(combined)
