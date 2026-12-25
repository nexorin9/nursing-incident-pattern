"""脱敏扫描验收（Task 40 · 核心差异化 M6）。

覆盖：四类可识别信息（姓名 / 住院号 / 床号 / 身份证样式串，含全角数字与
书写变体）各一例命中、**正常脱敏文本不误杀**（金标准 R1 例「以床号『3床』
呼叫患者」「腕带与姓名两种查对方式」是临床表述非可识别明细）、入库路径
命中整条拒收（ingest_status=rejected + reject_reason，不截断后继续）、
写回路径二次扫描命中阻断、拒收计数与不可解析清单条数相等、incident_no
不扫、拒收原因不含明文 PII。
"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

PROJECT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_DIR / "tests"))

from fake_servers.writeback_server import (  # noqa: E402
    scripted_writeback_transport,
    written_back_response,
)
from nursing_incident_pattern.models import IncidentEvent, IngestStatus, SourceChannel  # noqa: E402
from nursing_incident_pattern.sanitize import (  # noqa: E402
    CATEGORY_LABELS,
    PII_PATTERNS,
    sanitize_batch,
    sanitize_event,
    scan_pii,
    scan_text,
    scan_writeback_body,
)
from nursing_incident_pattern.writeback import (  # noqa: E402
    EvidenceRowPayload,
    WritebackClient,
    WritebackCoordinator,
    WritebackRequest,
    WritebackStore,
)

BASE_URL = "https://qc.hospital.local"
TOKEN = "fake-token"


def _event(no: str, narrative: str) -> IncidentEvent:
    return IncidentEvent(
        batch_ref="t40", incident_no=no, dept_code="D01", dept_dict_version="v1",
        reported_at="2026-01-05", narrative=narrative, source_channel=SourceChannel.FILE,
        ingest_status=IngestStatus.OK,
    )


# -- 四类命中各一例 ----------------------------------------------------------


def test_id_card_hit():
    """身份证样式串命中（18 位结构化）。"""

    hits = scan_pii("患者身份证 110101199001011234 未查对")
    assert any(h.category == "id_card" for h in hits)


def test_id_card_fullwidth_hit():
    """全角数字身份证变体命中（NFKC 归一后匹配）。"""

    fullwidth = "１１０１０１１９９００１０１１２３４"  # 全角 18 位
    hits = scan_pii(f"身份证 {fullwidth}")
    assert any(h.category == "id_card" for h in hits)


def test_admission_no_hit():
    """住院号样式串命中（关键词锚定）。"""

    for text in ("住院号: ZY20260001", "病案号：MRN12345", "门诊号 AB123456"):
        hits = scan_pii(text)
        assert any(h.category == "admission_no" for h in hits), f"未命中：{text}"


def test_bed_no_hit():
    """床号样式串命中（床号+冒号，或床室组合）。"""

    for text in ("床号: 12", "床位号：30", "患者 12床-301室"):
        hits = scan_pii(text)
        assert any(h.category == "bed_no" for h in hits), f"未命中：{text}"


def test_name_hit():
    """姓名样式串命中（姓名/患者姓名/病人姓名 + 冒号 + 汉字；含全角冒号变体）。"""

    for text in ("姓名: 张三", "患者姓名：李四", "姓名：欧阳明"):
        hits = scan_pii(text)
        assert any(h.category == "name" for h in hits), f"未命中：{text}"


def test_all_four_categories_registered():
    assert set(PII_PATTERNS) == {"id_card", "admission_no", "bed_no", "name"}
    assert set(CATEGORY_LABELS) == {"id_card", "admission_no", "bed_no", "name"}


# -- 正常脱敏文本不误杀 ------------------------------------------------------


def test_no_false_kill_on_masked_clinical_text():
    """脱敏临床表述不误杀（角色称谓、金标准 R1 例的床号/姓名关键词）。"""

    normal_texts = [
        "责任护士未执行双人核对即给药",  # 角色，无姓名
        "夜间发药时以床号「3床」呼叫患者并核对药名后发药",  # 金标准 R1 例：裸床号是临床表述
        "未使用腕带与姓名两种查对方式",  # 「姓名」是查对方式关键词，非姓名值
        "危急值接报后未双人核对，未及时通知医师",
        "交接班仅口头交代，记录未签字",
        "值班护士擅自离岗，病房通讯不畅",
        "护理级别标识未悬挂，床头卡未更换",
        "",  # 空经过
    ]
    for text in normal_texts:
        hits = scan_pii(text)
        assert not hits, f"脱敏文本被误杀：{text!r} → {hits}"


def test_incident_no_not_scanned():
    """incident_no 仅作院内关联键，不扫（事件号含数字不触发）。"""

    # sanitize_event 只扫 narrative，不扫 incident_no
    event = _event("AE2026001199", "腕带未佩戴")  # 事件号含长数字串
    sanitized = sanitize_event(event)
    assert sanitized.ingest_status == IngestStatus.OK, "incident_no 不触发拒收"


# -- 入库路径：命中整条拒收 --------------------------------------------------


def test_sanitize_event_rejects_pii():
    """命中可识别信息 → 整条拒收（ingest_status=rejected + reject_reason）。"""

    event = _event("E001", "患者张三，姓名: 李四，床号: 12 未查对身份")
    sanitized = sanitize_event(event)
    assert sanitized.ingest_status == IngestStatus.REJECTED
    assert "脱敏扫描" in sanitized.reject_reason
    # 不截断后继续用：整条拒收（narrative 原样保留，但状态 rejected）
    assert sanitized.narrative == event.narrative


def test_sanitize_event_passes_clean():
    """无命中 → 状态不变（OK）。"""

    event = _event("E002", "腕带未佩戴，呼叫床号给药")
    sanitized = sanitize_event(event)
    assert sanitized.ingest_status == IngestStatus.OK
    assert sanitized.reject_reason == ""


def test_sanitize_batch_count_equals_entries():
    """拒收计数与不可解析清单条数相等。"""

    events = [
        _event("E001", "责任护士未双人核对"),  # 干净
        _event("E002", "姓名: 张三 未查对"),  # PII
        _event("E003", "住院号: ZY2026001"),  # PII
        _event("E004", "腕带未佩戴"),  # 干净
        _event("E005", "身份证 110101199001011234"),  # PII
    ]
    result = sanitize_batch(events)
    assert result.rejected_count == 3
    assert len(result.rejected_entries) == result.rejected_count, "拒收计数 == 清单条数"
    assert result.scanned == 5
    # 清单条目带 incident_no + 类别（无明文 PII）
    rejected_ids = {e["incident_no"] for e in result.rejected_entries}
    assert rejected_ids == {"E002", "E003", "E005"}


def test_reject_reason_has_no_plaintext_pii():
    """拒收原因只报类别计数，不含明文 PII。"""

    event = _event("E006", "姓名: 张三丰 床号: 99")
    result = scan_text(event.narrative)
    assert result.has_pii
    assert "张三丰" not in result.reject_reason, "拒收原因不得含明文姓名"
    assert "99" not in result.reject_reason or "床号" in result.reject_reason
    # 命中预览脱敏（首字符 + ***）
    for hit in result.hits:
        assert "***" in hit.preview


# -- 写回路径：二次扫描阻断 --------------------------------------------------


def test_scan_writeback_body_detects_pii():
    """写回前二次扫描证据句 + 模式族名，命中可识别信息。"""

    body = {
        "pattern_name": "身份查对缺失族",
        "evidence_rows": [
            {"incident_no": "E001", "source_line": 2, "evidence_sentence": "姓名: 张三 未查对腕带"},
        ],
    }
    result = scan_writeback_body(body)
    assert result.has_pii
    assert any(h.category == "name" for h in result.hits)


def test_scan_writeback_body_clean():
    body = {
        "pattern_name": "身份查对缺失族",
        "evidence_rows": [
            {"incident_no": "E001", "source_line": 2, "evidence_sentence": "以床号核对身份，未用腕带"},
        ],
    }
    assert scan_writeback_body(body).has_pii is False


def test_coordinator_blocks_writeback_on_pii():
    """协调器出站前二次扫描：命中阻断写回（不落库、不出站）。"""

    record: list = []
    transport = scripted_writeback_transport([written_back_response()], record)
    client = WritebackClient(BASE_URL, TOKEN, client=httpx.Client(transport=transport))
    store = WritebackStore()
    coordinator = WritebackCoordinator(client, store)

    req = WritebackRequest(
        batch_ref="2026Q1", pattern_id="PAT-R1-001", pattern_fid="PF-abc",
        pattern_name="身份查对缺失族", involved_departments=("心内科",), event_count=1,
        evidence_rows=(EvidenceRowPayload("E001", 2, "姓名: 张三 未查对腕带"),),
        rule_refs=("R1",), reviewer="护理部主任", reviewed_at="2026-03-01T10:00:00",
    )
    result = coordinator.write_back(req)
    assert result.status == "rejected"
    assert result.error_code == "sanitize_blocked"
    assert "脱敏" in result.detail
    assert len(record) == 0, "命中阻断写回（不出站）"
    assert store.report_count() == 0, "阻断不产生报告"


def test_coordinator_allows_clean_writeback():
    """脱敏干净的写回正常出站 + 落库。"""

    record: list = []
    transport = scripted_writeback_transport([written_back_response()], record)
    client = WritebackClient(BASE_URL, TOKEN, client=httpx.Client(transport=transport))
    store = WritebackStore()
    coordinator = WritebackCoordinator(client, store)

    req = WritebackRequest(
        batch_ref="2026Q1", pattern_id="PAT-R1-001", pattern_fid="PF-abc",
        pattern_name="身份查对缺失族", involved_departments=("心内科",), event_count=1,
        evidence_rows=(EvidenceRowPayload("E001", 2, "以床号核对身份，未用腕带"),),
        rule_refs=("R1",), reviewer="护理部主任", reviewed_at="2026-03-01T10:00:00",
    )
    result = coordinator.write_back(req)
    assert result.status == "written_back"
    assert len(record) == 1
    assert store.report_count() == 1
