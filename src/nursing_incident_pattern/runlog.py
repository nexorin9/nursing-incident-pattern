"""结构化日志 + 运行摘要（M8 · Task 50）。

**结构化日志**：JSON 行输出，含批次 id、族 id、阶段、耗时与错误码；日志落
**用户目录状态区**（`~/.nursing_incident_pattern/`）而非项目子目录——跑批
痕迹与项目源码分离，重装/清理项目不丢运维日志。

**运行摘要**：每轮跑批产出六项计数——收事件数、拒收数、聚类数、待确认数、
拒判数、写回数（`RunSummary`）。统一错误码枚举（`models.ErrorCode`）贯穿
取数、判定、模型、写回各阶段。
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence


def default_state_dir() -> Path:
    """用户目录状态区（日志与运行态落这里，不在项目子目录）。"""

    return Path.home() / ".nursing_incident_pattern"


@dataclass(frozen=True)
class RunSummary:
    """一轮跑批的运行摘要（六项计数）。"""

    events_received: int = 0  # 收事件数
    events_rejected: int = 0  # 拒收数（脱敏扫描 / 不可解析）
    clusters: int = 0  # 聚类数（模式族）
    pending_confirmation: int = 0  # 待确认数（无依据 NO_BASIS）
    undecidable: int = 0  # 拒判数（UNDECIDABLE → 待补证据）
    written_back: int = 0  # 写回数

    def to_dict(self) -> dict:
        return {
            "events_received": self.events_received,
            "events_rejected": self.events_rejected,
            "clusters": self.clusters,
            "pending_confirmation": self.pending_confirmation,
            "undecidable": self.undecidable,
            "written_back": self.written_back,
        }

    SIX_COUNTS = (
        "events_received",
        "events_rejected",
        "clusters",
        "pending_confirmation",
        "undecidable",
        "written_back",
    )


def compute_run_summary(
    events_received: int = 0,
    events_rejected: int = 0,
    clusters: int = 0,
    hits: Sequence = (),
    written_back: int = 0,
) -> RunSummary:
    """从跑批产物算运行摘要六项计数。

    `hits` 是 `RuleHit` 列表：待确认数 = verdict_status NO_BASIS 的命中数，
    拒判数 = verdict_status UNDECIDABLE 的命中数（从判定结果计数）。
    """

    from .models import VerdictStatus

    pending = sum(1 for h in hits if h.verdict_status == VerdictStatus.NO_BASIS)
    undecidable = sum(1 for h in hits if h.verdict_status == VerdictStatus.UNDECIDABLE)
    return RunSummary(
        events_received=events_received,
        events_rejected=events_rejected,
        clusters=clusters,
        pending_confirmation=pending,
        undecidable=undecidable,
        written_back=written_back,
    )


class RunLogger:
    """结构化日志：JSON 行（批次 id、族 id、阶段、耗时、错误码）。

    落用户目录状态区（`default_state_dir()/run.log`）而非项目子目录。
    每行一个合法 JSON 对象（test_doctor 断言可逐行 json.loads）。
    """

    def __init__(self, log_path: str | Path | None = None) -> None:
        self._path = Path(log_path) if log_path is not None else default_state_dir() / "run.log"

    @property
    def path(self) -> Path:
        return self._path

    def log(
        self,
        batch_id: str = "",
        family_id: str = "",
        phase: str = "",
        elapsed_ms: float = 0.0,
        error_code: str = "",
        **extra,
    ) -> dict:
        """写一条结构化日志（JSON 行），返回该条 dict。"""

        entry = {
            "ts": dt.datetime.now().isoformat(timespec="seconds"),
            "batch_id": batch_id,
            "family_id": family_id,
            "phase": phase,
            "elapsed_ms": round(float(elapsed_ms), 3),
            "error_code": error_code,
        }
        entry.update(extra)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def read(self) -> list[dict]:
        """回读日志（合法 JSON 行列表）。"""

        if not self._path.is_file():
            return []
        entries = []
        for line in self._path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append(json.loads(line))
        return entries
