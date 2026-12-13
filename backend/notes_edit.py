"""笔记的"块"模型与按块插图：点哪一行、截哪一帧、图插到哪里。

为什么需要这一层：``marked`` 在浏览器里把 Markdown 渲染成一棵 DOM，后端如果自己
用正则另切一套"块"，两边对"一个顶层块"的理解迟早错位（方案 §1.1 A1）。因此这里
定义**唯一真源**：``parse_blocks`` 切出的块序号就是前端 ``data-block-index``，
``GET /api/task/{id}/blocks`` 原样吐给前端；前端渲染后块数对不上就禁用按钮，
而不是静默错位。

对齐用 Dice 系数（字符二元组）而不是编辑距离：中文口播与笔记措辞差异大，
二元组重合度对"同一句话的改写"最宽容，且 O(n) 可算。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Iterable, Sequence

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_HR_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
# 对齐前要抹掉的 Markdown 记号（粗体、行内代码、链接、图片）
_INLINE_NOISE_RE = re.compile(r"(`{1,3}|\*{1,3}|_{1,3}|~~|!?\[[^\]]*\]\([^)]*\))")


@dataclass
class Block:
    index: int
    kind: str  # heading / paragraph / list_item / quote / table / code / hr / image
    text: str  # 原始 Markdown 行（含记号）
    start_line: int  # 0 基，闭
    end_line: int  # 0 基，开
    level: int = 0  # 标题层级，或列表缩进层面
    children: list[int] = field(default_factory=list)  # 子块（列表项内的段落等）

    @property
    def line_count(self) -> int:
        return self.end_line - self.start_line


def parse_blocks(markdown: str) -> list[Block]:
    """把 Markdown 切成顶层块。同一个块里的行共享块序号。"""
    text = markdown.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    blocks: list[Block] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        start = index

        fence = line.lstrip()
        if fence.startswith("```"):
            index += 1
            while index < len(lines) and not lines[index].lstrip().startswith("```"):
                index += 1
            index = min(index + 1, len(lines))
            blocks.append(Block(len(blocks), "code", "\n".join(lines[start:index]), start, index))
            continue

        heading = _HEADING_RE.match(line)
        if heading:
            blocks.append(
                Block(len(blocks), "heading", line, start, start + 1, level=len(heading.group(1)))
            )
            index += 1
            continue

        if _HR_RE.match(line):
            blocks.append(Block(len(blocks), "hr", line, start, start + 1))
            index += 1
            continue

        if _is_table_start(lines, index):
            index += 2
            while index < len(lines) and lines[index].strip().startswith("|"):
                index += 1
            blocks.append(Block(len(blocks), "table", "\n".join(lines[start:index]), start, index))
            continue

        quote = _QUOTE_RE.match(line)
        if quote:
            index += 1
            while index < len(lines) and _QUOTE_RE.match(lines[index]):
                index += 1
            blocks.append(Block(len(blocks), "quote", "\n".join(lines[start:index]), start, index))
            continue

        item = _LIST_RE.match(line)
        if item:
            indent = len(item.group(1).replace("\t", "  "))
            index += 1
            # 续行：缩进比列表项更深的非空行仍然属于这一项（D2：不劈断列表）
            while index < len(lines):
                nxt = lines[index]
                if not nxt.strip() or _LIST_RE.match(nxt) or _HEADING_RE.match(nxt):
                    break
                if len(nxt) - len(nxt.lstrip()) <= indent:
                    break
                index += 1
            blocks.append(
                Block(
                    len(blocks),
                    "list_item",
                    "\n".join(lines[start:index]),
                    start,
                    index,
                    level=indent // 2,
                )
            )
            continue

        if _IMAGE_RE.fullmatch(line.strip()):
            blocks.append(Block(len(blocks), "image", line.strip(), start, start + 1))
            index += 1
            continue

        # 普通段落：连续的非空、非特殊行
        index += 1
        while index < len(lines):
            nxt = lines[index]
            if not nxt.strip():
                break
            if (
                _HEADING_RE.match(nxt)
                or _HR_RE.match(nxt)
                or _QUOTE_RE.match(nxt)
                or _LIST_RE.match(nxt)
                or nxt.lstrip().startswith("```")
                or _is_table_start(lines, index)
            ):
                break
            index += 1
        blocks.append(Block(len(blocks), "paragraph", "\n".join(lines[start:index]), start, index))
    return blocks


def _is_table_start(lines: Sequence[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    head = lines[index].strip()
    return head.startswith("|") and bool(_TABLE_SEP_RE.match(lines[index + 1]))


def match_text(block: Block) -> str:
    """喂给对齐算法的文本：抹掉 Markdown 记号、图片，只留字。"""
    text = _IMAGE_RE.sub("", block.text)
    text = _INLINE_NOISE_RE.sub("", text)
    text = re.sub(r"^\s*(#{1,6}\s*|[-*+]\s+|\d+[.)]\s+|>\s?)", "", text, flags=re.M)
    return re.sub(r"\s+", "", text)


def bigrams(text: str) -> set[str]:
    cleaned = re.sub(r"\s+", "", text)
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


def dice_similarity(left: str, right: str) -> float:
    """字符二元组 Dice 系数，0~1。两边都空时算 0（没有可对齐的内容）。"""
    a, b = bigrams(left), bigrams(right)
    if not a or not b:
        return 0.0
    overlap = len(a & b)
    return 2.0 * overlap / (len(a) + len(b))


# 笔记自带的时间戳：`[00:16]`、`[01:02:03]`、标题上的区间 `[00:00-00:50]`
_TIMESTAMP_RE = re.compile(
    r"\[\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})"
    r"(?:\s*[-–—~]\s*(?:\d{1,2}:)?\d{1,2}:\d{2})?\s*\]"
)


def parse_timestamp(text: str) -> float | None:
    """取文本里第一个时间戳的起始秒数。

    比模糊匹配可信得多：笔记是模型按转写写的，它标出来的 `[00:16]` 就是那一句的
    真实起点；Dice 对齐只是在没有时间戳时兜底。
    """
    match = _TIMESTAMP_RE.search(text or "")
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return float(int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds))


@dataclass
class Alignment:
    block_index: int
    segment_index: int
    score: float


def align_blocks(
    blocks: Iterable[Block],
    segments: Sequence[object],
    *,
    min_score: float = 0.2,
    lookahead: int = 80,
    max_window: int = 6,
) -> list[Alignment | None]:
    """把每个块对到最像的转写分段。

    对齐的是**窗口**（1~6 个连续分段拼起来）而不是单个分段：笔记里一段话通常是
    转写里三五句的改写，只跟单句比 Dice 会被长度差稀释到 0.1 上下——实测一份
    159 段 / 30 块的笔记，单句比对最高只有 0.21，按 0.25 的阈值是 0 命中；
    换成窗口拼接后同样的数据能到 0.31~0.64。命中后窗口的**第一个**分段就是起点。

    块与分段在时间上同序，所以只在前一个命中位置之后 ``lookahead`` 个分段里找。
    """
    segment_sets = [bigrams(str(getattr(segment, "text", "") or "")) for segment in segments]
    results: list[Alignment | None] = []
    cursor = 0
    for block in blocks:
        if block.kind in {"heading", "hr"}:
            results.append(None)
            continue
        query = bigrams(match_text(block))
        if not query:
            results.append(None)
            continue
        best: Alignment | None = None
        limit = min(len(segment_sets), cursor + lookahead)
        for start in range(cursor, limit):
            window: set[str] = set()
            for width in range(1, max_window + 1):
                if start + width > len(segment_sets):
                    break
                window |= segment_sets[start + width - 1]
                # 窗口比查询长太多就没有可比性，早点收
                if len(window) > len(query) * 3 + 30:
                    break
                if not window:
                    continue
                score = 2.0 * len(query & window) / (len(query) + len(window))
                if score >= min_score and (best is None or score > best.score):
                    best = Alignment(block.index, start, round(score, 4))
        if best is not None:
            cursor = best.segment_index
        results.append(best)
    return results


def resolve_block_times(
    blocks: Sequence[Block], segments: Sequence[object]
) -> list[dict[str, object]]:
    """给每个块算「该截哪一秒」，返回 ``[{"seconds": float|None, "source": ...}]``。

    优先级：笔记自带 ``[MM:SS]`` > 与转写分段对齐 > 沿用上一块（标题带了区间时，
    它下面的段落至少能落到这一节的开头，而不是全篇 00:00）。
    """
    alignments = align_blocks(blocks, segments) if segments else [None] * len(blocks)
    resolved: list[dict[str, object]] = []
    current: float | None = None
    for block, alignment in zip(blocks, alignments):
        seconds = parse_timestamp(block.text)
        source: str | None = "note" if seconds is not None else None
        if seconds is None and alignment is not None:
            segment = segments[alignment.segment_index]
            seconds = float(getattr(segment, "start", 0) or 0)
            source = "aligned"
        if seconds is None:
            seconds, source = current, ("inherited" if current is not None else None)
        else:
            current = seconds
        resolved.append({"seconds": seconds, "source": source})
    return resolved


def block_hash(block: Block) -> str:
    """块指纹：重生成笔记后靠它把上一次插的图放回原处。"""
    payload = f"{block.kind}|{match_text(block)}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def render_image_line(alt: str, src: str, indent: int = 0) -> str:
    pad = " " * indent
    return f"{pad}![{alt}]({src})"


def insert_image_after_block(
    markdown: str, block_index: int, alt: str, src: str
) -> str:
    """在第 ``block_index`` 块之后插入图片。

    列表项后面插图时用 4 空格续行（D2 已拍板），避免把列表劈断成两段。
    """
    blocks = parse_blocks(markdown)
    if block_index < 0 or block_index >= len(blocks):
        raise IndexError(f"块序号越界：{block_index}（共 {len(blocks)} 块）")
    target = blocks[block_index]
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    image_line = render_image_line(alt, src, indent=4 if target.kind == "list_item" else 0)
    insert_at = target.end_line
    lines[insert_at:insert_at] = ([""] if target.kind != "list_item" else []) + [image_line]
    return "\n".join(lines)


def remove_image(markdown: str, src: str) -> tuple[str, int]:
    """删掉引用 ``src`` 的图片行，返回 (新 Markdown, 删掉的行数)。"""
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kept: list[str] = []
    removed = 0
    for line in lines:
        match = _IMAGE_RE.search(line)
        if match and match.group(2) == src:
            removed += 1
            continue
        kept.append(line)
    text = "\n".join(kept)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text, removed


def replace_image(markdown: str, src: str, new_src: str) -> tuple[str, int]:
    """把引用 ``src`` 的图片行**原地**换成 ``new_src``，返回 (新 Markdown, 替换行数)。

    原地改 src 而不是「删一行再插一行」：插图位置由块序号决定，删行会让后面的块
    整体前移，图就落到上一块去了（图片行替换时的经典错位）。
    """
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    replaced = 0
    for index, line in enumerate(lines):
        match = _IMAGE_RE.search(line)
        if match and match.group(2) == src:
            start, end = match.span(2)
            lines[index] = line[:start] + new_src + line[end:]
            replaced += 1
    return "\n".join(lines), replaced


def block_image_files(markdown: str, block: Block) -> list[str]:
    """某块「名下」的截图文件名：块本身是图片，或紧跟在块后的图片行。

    列表项后的图片行是 4 空格缩进续行，``strip()`` 后按整行图片匹配。
    """
    if block.kind == "image":
        match = _IMAGE_RE.search(block.text)
        return [match.group(2).rsplit("/", 1)[-1]] if match else []
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    files: list[str] = []
    # 列表项里的图片是缩进续行，属于块自身文本
    for line in block.text.split("\n"):
        match = _IMAGE_RE.fullmatch(line.strip())
        if match:
            files.append(match.group(2).rsplit("/", 1)[-1])
    index = block.end_line
    while index < len(lines):
        if not lines[index].strip():
            index += 1
            continue
        match = _IMAGE_RE.fullmatch(lines[index].strip())
        if not match:
            break
        files.append(match.group(2).rsplit("/", 1)[-1])
        index += 1
    return files


def blocks_payload(
    blocks: Sequence[Block], alignments: Sequence[Alignment | None] | None = None
) -> list[dict]:
    """``GET /api/task/{id}/blocks`` 的返回体：序号 + 指纹 + 文本 + 对齐结果。"""
    aligned = list(alignments or [])
    payload: list[dict] = []
    for block in blocks:
        entry = {
            "index": block.index,
            "kind": block.kind,
            "level": block.level,
            "hash": block_hash(block),
            "text": block.text,
            "start_line": block.start_line,
            "end_line": block.end_line,
        }
        if block.index < len(aligned) and aligned[block.index] is not None:
            item = aligned[block.index]
            entry["segment_index"] = item.segment_index
            entry["score"] = item.score  # type: ignore[union-attr]
        payload.append(entry)
    return payload
