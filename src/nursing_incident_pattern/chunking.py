"""中文文本切分（M2 第一段）。

照参考实现的两个形状落地（`github_ref/graphrag/packages/graphrag-chunking/`）：

* `SentenceChunker.chunk` —— 按句切分、每块带 start_char/end_char 原文偏移，
  且修正分词器裁剪空白造成的偏移漂移 → 本模块 `split_sentences`：中文句末
  标点切句，标点与其后紧跟的收束引号/括号归前句，偏移逐字对准原文
  （证据句要能点回原文，偏移不许漂）。nltk 的分词器不覆盖中文标点习惯，
  此处用中文标点规则改写，机制（句块 + 偏移）保留。
* `TokenChunker.chunk` / `split_text_on_tokens` —— size + overlap 的滑动
  窗口 → 本模块 `slide_window`：按字符滑窗（离线环境无分词器依赖，
  字符窗是令牌窗的保守等价），start 每轮前进 size − overlap。

组合入口 `chunk_narrative`：句子切分优先，超长单句回落滑窗；**内容不丢**
——非重叠块的偏移连续覆盖原文，重叠块的并集覆盖原文（测试断言）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: 句末标点（中文优先，英文半角一并纳入）。
SENTENCE_END = "。！？!?；;\n"

#: 句末标点之后允许跟随的收束符号（引号/括号/省略号），归入前句。
_CLOSERS = "」』”’）)】》>…‥"

#: 连续空白（切分后用于偏移修正的容忍集）。
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class TextChunk:
    """一个文本块及其在原文中的逐字偏移（end 为开区间）。"""

    text: str
    start_char: int
    end_char: int

    def covers(self, other: "TextChunk") -> bool:
        return self.start_char <= other.start_char and other.end_char <= self.end_char


def split_sentences(text: str) -> list[TextChunk]:
    """按句末标点切分；标点与紧随的收束引号/括号归前句。

    与参考实现一致的偏移修正：切出的块去掉首尾空白后，用 `text.find`
    把偏移拨回原文的真实位置（分词器裁剪空白会让 start 漂前）。
    """

    chunks: list[TextChunk] = []
    start = 0
    length = len(text)
    index = 0
    while index < length:
        char = text[index]
        if char in SENTENCE_END:
            end = index + 1
            # 收束符号跟随：「责任护士。」→ 句号后的引号/括号并入本句
            while end < length and text[end] in _CLOSERS:
                end += 1
            chunk = text[start:end].strip()
            if chunk:
                actual_start = text.find(chunk, start)
                chunks.append(
                    TextChunk(chunk, actual_start, actual_start + len(chunk))
                )
            start = end
        index += 1
    tail = text[start:].strip()
    if tail:
        actual_start = text.find(tail, start)
        chunks.append(TextChunk(tail, actual_start, actual_start + len(tail)))
    return chunks


def slide_window(text: str, size: int, overlap: int) -> list[TextChunk]:
    """字符滑动窗口（`split_text_on_tokens` 的形状：start 每轮前进 size−overlap）。

    `size` 为块长（字符），`overlap` 为相邻块重叠字符数；要求
    0 ≤ overlap < size，否则不会前进（抛错而不是死循环）。
    """

    if size <= 0:
        raise ValueError(f"滑窗块长必须为正：{size}")
    if not 0 <= overlap < size:
        raise ValueError(f"重叠必须满足 0 ≤ overlap < size：overlap={overlap}, size={size}")
    text = text.strip()
    if not text:
        return []
    chunks: list[TextChunk] = []
    start = 0
    step = size - overlap
    while start < len(text):
        end = min(start + size, len(text))
        chunks.append(TextChunk(text[start:end], start, end))
        if end == len(text):
            break
        start += step
    return chunks


def chunk_narrative(text: str, max_chunk: int = 240, overlap: int = 40) -> list[TextChunk]:
    """事件经过切分主入口：句子切分优先，超长单句回落滑窗。

    返回的块序列满足「内容不丢」：
    * 句板块的偏移连续（相邻块之间只隔被去掉的空白）；
    * 任一超过 `max_chunk` 的句子被滑窗块完全覆盖（并集含原文）。
    """

    stripped = text.strip()
    if not stripped:
        return []
    chunks: list[TextChunk] = []
    for sentence in split_sentences(stripped):
        if len(sentence.text) <= max_chunk:
            chunks.append(sentence)
            continue
        # 超长句：在句子内部做滑窗，偏移平移到整段原文坐标系
        base = sentence.start_char
        for part in slide_window(sentence.text, max_chunk, overlap):
            chunks.append(
                TextChunk(part.text, base + part.start_char, base + part.end_char)
            )
    return chunks


def covered_text(chunks: list[TextChunk], source: str) -> str:
    """按偏移拼回被块覆盖的原文（重叠区只保留一次），供「内容不丢」断言。"""

    mask = [False] * len(source)
    for chunk in chunks:
        for index in range(chunk.start_char, min(chunk.end_char, len(source))):
            mask[index] = True
    return "".join(char for char, flagged in zip(source, mask) if flagged)


def normalize_whitespace(text: str) -> str:
    """比较用：把连续空白压成单个空格并去首尾。"""

    return _WHITESPACE.sub(" ", text).strip()
