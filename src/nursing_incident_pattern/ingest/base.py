"""取数适配层抽象（M1）。

三种取数形态——A1 文件投递、A2 正式接口、A3 只读库视图——各注册一个 adapter，
但都必须产出同一个 `IncidentEvent` 结构（spec.md 2.1 / 2.2 一致性要求）。

「逐文件读取、单个文件坏数据跳过并计数、不中断整批」的行为沿用参考实现的
输入遍历形状（`InputReader._iterate_files`：逐文件 try/except 跳过并计数）。
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from pathlib import Path

from ..models import BatchReadResult, IncidentEvent, SourceChannel

logger = logging.getLogger(__name__)


class IncidentReader(ABC):
    """事件来源读取器抽象。"""

    def __init__(self, source_channel: SourceChannel) -> None:
        self.source_channel = source_channel

    @abstractmethod
    def read_file(self, path: Path) -> list[IncidentEvent]:
        """读取单个来源文件，返回该文件产出的事件。"""

    @abstractmethod
    def missing_columns(self) -> dict[str, list[str]]:
        """返回「来源文件 → 缺失的必需列」，用于整批拒收并列明缺哪列。"""

    def read_batch(self, inbox: Path, batch_ref: str) -> BatchReadResult:
        """遍历投递目录下的全部来源文件，汇总为一批事件。

        单个文件读失败（编码、结构、IO）只跳过该文件并计数，不中断整批——
        护理部一个科室的表坏了，不该让其余科室的表也进不来。
        """

        result = BatchReadResult(batch_ref=batch_ref, events=[])
        paths = sorted(p for p in inbox.rglob("*") if p.is_file())
        result.files_seen = len(paths)
        for path in paths:
            try:
                result.events.extend(self.read_file(path))
            except Exception as exc:  # noqa: BLE001 - 单文件失败不应中断整批
                result.files_failed += 1
                logger.warning("读取失败，跳过该文件：%s（%s）", path.name, exc)
                result.missing_columns = result.missing_columns or {}
                result.missing_columns[str(path.name)] = [f"读取失败：{exc}"]
        # 读取器积累的诊断（不可解析清单等）并入批次结果——失败可见，不静默
        details = getattr(self, "unparsable_details", None)
        if details:
            result.unparsable_details.extend(details)
            result.unparsable_rows = len(result.unparsable_details)
        return result
