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
from bisect import bisect_left, bisect_right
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
# 笔记的小节标题带着区间：「## 工具定位与下载 [00:00-00:19]」。
# 这是成稿时由代码（目录行）或模型（正文小节）写进去的、与转录同源的时间，
# 比"猜哪句话像转录"可靠，用来圈定每节的搜索窗口。
_HEADING_TIME_RE = re.compile(
    r"\[\s*(\d{1,3}:\d{2}(?::\d{2})?)\s*(?:[-–—~～至]\s*(\d{1,3}:\d{2}(?::\d{2})?))?\s*\]"
)
# 超过这个段数的节窗按"从游标起这么多段"截断：有些笔记只有两三个大标题，
# 一节横跨几千段时不能每次全表扫。
_MAX_SECTION_WINDOW = 400
# 没有时间戳、但标题带这些字样的小节是软件自己写的附录（点评与分析、来源…），
# 正文不在视频里，不能拿去和字幕对齐。
_APPENDIX_HEADING_RE = re.compile(r"(点评|评论|分析|总结|结语|来源)")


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


@dataclass
class Alignment:
    block_index: int
    segment_index: int
    score: float
    # 句向量给出的余弦（0~1，仅当启用了本地语义模型才有意义）
    semantic: float = 0.0
    # "text" = 字面二元组命中；"semantic" = 句向量命中（字面没到门槛）
    method: str = "text"


@dataclass(frozen=True)
class Section:
    """笔记里一节（从带时间的小节标题到下一个带时间的标题）对应的时间段。"""

    start: float
    end: float | None
    first_block: int
    last_block: int


def parse_clock(value: str) -> float | None:
    """``MM:SS`` / ``HH:MM:SS`` → 秒；解析不了返回 None。"""
    parts = value.split(":")
    if len(parts) not in {2, 3}:
        return None
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    if any(number < 0 for number in numbers):
        return None
    if len(numbers) == 2:
        return float(numbers[0] * 60 + numbers[1])
    return float(numbers[0] * 3600 + numbers[1] * 60 + numbers[2])


def block_time_range(block: Block) -> tuple[float, float | None] | None:
    """标题行里写的 ``[起点-终点]``（只写起点也认）；没有或解析失败返回 None。"""
    if block.kind != "heading":
        return None
    match = _HEADING_TIME_RE.search(block.text)
    if not match:
        return None
    start = parse_clock(match.group(1))
    if start is None:
        return None
    end = parse_clock(match.group(2)) if match.group(2) else None
    if end is not None and end <= start:
        end = None
    return start, end


def section_map(
    blocks: Sequence[Block], *, transcript_end: float | None = None
) -> list[Section | None]:
    """每个块落在哪一节：带时间的小节标题开启一节，直到下一个带时间的标题。

    标题只写了起点时，终点取下一节起点（末节取转录结尾），这样单侧区间也能成窗。
    第一个带时间的标题之前的块没有节（``None``），沿用旧的"上一处对齐时间"兜底。
    """
    marks: list[tuple[int, float, float | None]] = []
    for block in blocks:
        found = block_time_range(block)
        if found is not None:
            marks.append((block.index, found[0], found[1]))
    sections: list[Section | None] = [None] * len(blocks)
    for order, (index, start, end) in enumerate(marks):
        if end is None:
            if order + 1 < len(marks):
                end = marks[order + 1][1]
            elif transcript_end is not None:
                end = transcript_end
        stop = marks[order + 1][0] if order + 1 < len(marks) else len(blocks)
        section = Section(start=start, end=end, first_block=index, last_block=stop - 1)
        for position in range(index, stop):
            sections[position] = section
    return sections


def _appendix_rows(blocks: Sequence[Block]) -> set[int]:
    """软件自己写的附录行（点评/分析/来源…）不该对齐到视频。

    这类小节标题没有时间戳，正文是模型对视频的评价而不是视频里说的话；它们和收尾
    字幕在字面/语义上都能蹭到分，会变成"每一行都指向 03:18"。判定只看"标题没带
    时间戳 + 标题词"——带时间戳的"总结"小节是正文，照常对齐。
    """
    excluded: set[int] = set()
    inside = False
    for block in blocks:
        if block.kind == "heading":
            has_time = block_time_range(block) is not None
            inside = (not has_time) and bool(_APPENDIX_HEADING_RE.search(block.text))
            continue
        if inside:
            excluded.add(block.index)
    return excluded


def align_blocks(
    blocks: Iterable[Block],
    segments: Sequence[object],
    *,
    min_score: float = 0.25,
    lookahead: int = 60,
    max_window: int = 6,
    scorer: object | None = None,
    semantic_min_score: float = 0.55,
) -> list[Alignment | None]:
    """把每个块对到最像的转写分段。

    块与分段在时间上同序。窗口优先取"本节标题里写的 [起点-终点]"对应的分段区间——
    笔记一条概括跳得比 ``lookahead`` 远时，旧实现会把游标卡在原地，后面所有行都
    对不上（用户看到的"后面每行都是 01:32"）；按节定窗后，单条跳跃只影响它自己。
    节外（或标题没带时间）仍然只在前一个命中位置之后 ``lookahead`` 个分段里找。
    低于 ``min_score`` 视为"这段是模型自己加的，不是原文"，返回 None。

    ``scorer`` 传本地句向量打分器（``semantic.SemanticScorer``）时，每个候选同时算
    字面 Dice 和语义余弦：两者任意一个过各自门槛就算命中（语义门槛
    ``semantic_min_score``），取"相对门槛的倍数"最高的候选。笔记常被改写成总结句，
    字面分很低但语义分很高，这正是句向量要补的缺口；不传则退回纯字面算法。
    """
    block_list = list(blocks)
    segment_texts = [str(getattr(segment, "text", "") or "") for segment in segments]
    segment_starts = [float(getattr(segment, "start", 0) or 0) for segment in segments]
    segment_bigrams = [bigrams(text) for text in segment_texts]
    sections = section_map(
        block_list, transcript_end=segment_starts[-1] if segment_starts else None
    )
    excluded = _appendix_rows(block_list)
    results: list[Alignment | None] = []
    cursor = 0
    for position, block in enumerate(block_list):
        if block.kind in {"heading", "hr"} or position in excluded:
            results.append(None)
            continue
        query = match_text(block)
        if not query:
            results.append(None)
            continue
        lower = cursor
        upper = min(len(segment_texts), cursor + lookahead)
        section = sections[position]
        if section is not None:
            lo = bisect_left(segment_starts, section.start - 1.0)
            hi = (
                bisect_right(segment_starts, section.end + 1.0)
                if section.end is not None
                else len(segment_texts)
            )
            if hi > lo:
                # 本节说了算：窗口起点就是节首，不继承游标——上一行若被语义匹配带到
                # 节外更晚的位置，会把这个窗口的起点也拖后，本节靠前的正确段就再也
                # 找不到了（"游标拖后 → 连续几行未对齐"）。顺序由下面"优先往前走"
                # 的并列规则保证。
                lower = lo
                upper = hi if hi - lo <= _MAX_SECTION_WINDOW else lo + _MAX_SECTION_WINDOW
        semantic_scores: list[float] = []
        if scorer is not None and upper > lower:
            try:
                semantic_scores = list(
                    scorer.similarities(query, segment_texts[lower:upper])  # type: ignore[attr-defined]
                )
            except Exception:  # pragma: no cover - 模型异常时退回字面算法
                semantic_scores = []
        best: Alignment | None = None
        best_rank = 0.0
        candidates: list[tuple[int, float, float, float, float]] = []
        query_set = bigrams(query)
        stop = min(upper, len(segment_bigrams))
        # 对齐的是**窗口**（1~max_window 个连续分段拼起来）而不是单个分段：笔记里一段
        # 话通常是转写里三五句的改写，只跟单句比 Dice 会被长度差稀释。实测一份 159 段 /
        # 30 块的笔记，单句最高 0.21（按 0.25 阈值 0 命中），窗口拼接后 0.31~0.64。
        # 命中后窗口的**第一个**分段就是起点。
        for start in range(lower, stop):
            window: set[str] = set()
            for width in range(1, max_window + 1):
                if start + width > stop:
                    break
                window |= segment_bigrams[start + width - 1]
                # 窗口比查询长太多就没有可比性，早点收
                if len(window) > len(query_set) * 3 + 30:
                    break
                if not window:
                    continue
                lexical = 2.0 * len(query_set & window) / (len(query_set) + len(window))
                offset = start - lower
                semantic = semantic_scores[offset] if offset < len(semantic_scores) else 0.0
                lexical_rank = lexical / min_score if min_score > 0 else 0.0
                semantic_rank = semantic / semantic_min_score if semantic_min_score > 0 else 0.0
                if lexical_rank < 1.0 and semantic_rank < 1.0:
                    continue
                rank = max(lexical_rank, semantic_rank)
                candidates.append((start, round(lexical, 4), semantic, rank, semantic_rank))
                best_rank = max(best_rank, rank)
        if candidates:
            # 语义分很平的场合（同一节里相邻两段都在讲登录），并列候选按"能往前走"挑：
            # 分数不低于最佳 95% 且在本行游标之后的最早一段，避免连续几行钉在同一秒。
            floor = best_rank * 0.95
            chosen = next(
                (item for item in candidates if item[3] >= floor and item[0] > cursor), None
            )
            if chosen is None:
                chosen = max(candidates, key=lambda item: item[3])
            candidate, lexical, semantic, _rank, semantic_rank = chosen
            lexical_rank = lexical / min_score if min_score > 0 else 0.0
            if semantic_rank > lexical_rank:
                best = Alignment(
                    block.index, candidate, round(semantic, 4), round(semantic, 4), "semantic"
                )
            else:
                best = Alignment(block.index, candidate, round(lexical, 4), round(semantic, 4))
        if best is not None:
            cursor = best.segment_index
        results.append(best)
    return results


def align_summary(alignments: Sequence[Alignment | None]) -> dict[str, int]:
    """对齐统计，供截图接口和调试接口回报"命中率"。"""
    total = sum(1 for item in alignments if item is not None)
    semantic = sum(1 for item in alignments if item is not None and item.method == "semantic")
    return {
        "rows": len(alignments),
        "aligned": total,
        "text_matches": total - semantic,
        "semantic_matches": semantic,
        "unmatched": len(alignments) - total,
    }


def block_time_estimates(
    blocks: Sequence[Block],
    alignments: Sequence[Alignment | None],
    segments: Sequence[object],
) -> list[float | None]:
    """每块的参考时间：对齐成功的用真实分段起点，没对齐的按本节区间插值。

    插值只用本节内前后两个已对齐块做线性内插（找不到锚点时用节起点/相邻锚点），
    这样"这一行大概在视频的哪一段"仍然有据可查，而不是整段都显示同一个秒数。
    第一个带时间的标题之前的块返回 None，交给前端沿用旧兜底。
    """
    block_list = list(blocks)
    segment_starts = [float(getattr(segment, "start", 0) or 0) for segment in segments]
    sections = section_map(
        block_list, transcript_end=segment_starts[-1] if segment_starts else None
    )
    aligned_times: list[float | None] = []
    for position, block in enumerate(block_list):
        alignment = alignments[position] if position < len(alignments) else None
        if alignment is not None and 0 <= alignment.segment_index < len(segment_starts):
            aligned_times.append(segment_starts[alignment.segment_index])
        else:
            aligned_times.append(None)
    estimates: list[float | None] = list(aligned_times)
    for position, block in enumerate(block_list):
        if estimates[position] is not None:
            continue
        section = sections[position]
        if section is None:
            continue
        previous_time: float | None = None
        previous_index: int | None = None
        for candidate in range(position - 1, section.first_block - 1, -1):
            if aligned_times[candidate] is not None:
                previous_time, previous_index = aligned_times[candidate], candidate
                break
        next_time: float | None = None
        next_index: int | None = None
        for candidate in range(position + 1, section.last_block + 1):
            if aligned_times[candidate] is not None:
                next_time, next_index = aligned_times[candidate], candidate
                break
        if (
            previous_time is not None
            and next_time is not None
            and previous_index is not None
            and next_index is not None
        ):
            ratio = (position - previous_index) / (next_index - previous_index)
            estimates[position] = previous_time + (next_time - previous_time) * ratio
        elif previous_time is not None:
            estimates[position] = previous_time
        elif next_time is not None:
            estimates[position] = next_time
        else:
            estimates[position] = section.start
    return estimates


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

    图片一律作为独立块插入：列表项后面也空一行、不缩进。
    1.5.1 之前给列表项插的是 4 空格缩进续行，结果是图片被当成列表项文字的一部分、
    悬停时冒出文字行的截图控件；独立成块后才走 kind="image" 的「换本地图/删除」控件。
    """
    blocks = parse_blocks(markdown)
    if block_index < 0 or block_index >= len(blocks):
        raise IndexError(f"块序号越界：{block_index}（共 {len(blocks)} 块）")
    target = blocks[block_index]
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    image_line = render_image_line(alt, src)
    insert_at = target.end_line
    lines[insert_at:insert_at] = ["", image_line, ""]
    return "\n".join(lines)


def normalize_list_images(markdown: str) -> tuple[str, int]:
    """把历史上「列表项后 4 空格缩进的图片续行」提升成独立图片块。

    旧版插图在列表项后面写 ``    ![截图](frames/x.jpg)``，解析时这段归进列表项文字，
    图片因此被当成文字行（拿到截图控件、悬停出现文字行控件）。这里把它拆出来：
    去掉缩进、前后各补一个空行，让它成为 kind="image" 的独立块。
    返回 (新 Markdown, 移动的图片数)。
    """
    text = markdown.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    _LIST_LINE_RE = re.compile(r"^\s{0,3}(?:[-*+]|\d+[.)])\s+")
    kept: list[str] = []
    moved = 0
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        image_only = bool(stripped) and _IMAGE_RE.fullmatch(stripped) is not None
        in_list = bool(kept) and (
            _LIST_LINE_RE.match(kept[-1]) is not None
            or (indent > 0 and kept[-1].startswith(" "))
        )
        if image_only and indent > 0 and in_list:
            # 连续的多张缩进图片一次搬完
            while index < len(lines):
                current = lines[index]
                if not current.strip() or _IMAGE_RE.fullmatch(current.strip()) is None:
                    break
                if kept and kept[-1].strip():
                    kept.append("")
                kept.append(current.strip())
                moved += 1
                index += 1
            if index < len(lines) and lines[index].strip():
                kept.append("")
            continue
        kept.append(line)
        index += 1
    return "\n".join(kept), moved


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
            entry["match_method"] = item.method  # type: ignore[union-attr]
            if item.semantic:  # type: ignore[union-attr]
                entry["segment_semantic"] = item.semantic  # type: ignore[union-attr]
        payload.append(entry)
    return payload


# 笔记里自带的时间戳（含标题上的区间）：[00:16]、[01:02:03]、[00:00-00:50]
_TIMESTAMP_RE = re.compile(
    r"\[\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})"
    r"(?:\s*[-\u2013\u2014~]\s*(?:\d{1,2}:)?\d{1,2}:\d{2})?\s*\]"
)


def parse_timestamp(text: str) -> float | None:
    """取文本里第一个时间戳的起始秒数。"""
    match = _TIMESTAMP_RE.search(text or "")
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return float(int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds))


def resolve_block_times(
    blocks: Sequence[Block], segments: Sequence[object]
) -> list[dict[str, object]]:
    """给每个块算「该截哪一秒」，返回 ``[{"seconds": float|None, "source": ...}]``。

    优先级：笔记自带 ``[MM:SS]`` > 与转写分段对齐（含句向量）> 沿用上一块。
    """
    alignments = align_blocks(blocks, segments) if segments else [None] * len(blocks)
    resolved: list[dict[str, object]] = []
    current: float | None = None
    for block, alignment in zip(blocks, alignments):
        seconds = parse_timestamp(block.text)
        source: str | None = "note" if seconds is not None else None
        if (
            seconds is None
            and alignment is not None
            and 0 <= alignment.segment_index < len(segments)
        ):
            segment = segments[alignment.segment_index]
            seconds = float(getattr(segment, "start", 0) or 0)
            source = "aligned"
        if seconds is None:
            seconds, source = current, ("inherited" if current is not None else None)
        else:
            current = seconds
        resolved.append({"seconds": seconds, "source": source})
    return resolved


def replace_image(markdown: str, src: str, new_src: str) -> tuple[str, int]:
    """把引用 ``src`` 的图片行原地换成 ``new_src``，返回 (新 Markdown, 替换行数)。

    原地改 src 而不是「删一行再插一行」：删行会让后面的块整体前移，图会落到上一块。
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
