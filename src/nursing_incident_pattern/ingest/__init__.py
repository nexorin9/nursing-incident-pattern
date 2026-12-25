"""取数适配层（M1）：三种取数形态各注册一个 adapter，产出同一内部结构。"""

from .base import IncidentReader
from .file_reader import CsvFileReader

__all__ = ["IncidentReader", "CsvFileReader"]
