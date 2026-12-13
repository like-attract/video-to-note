"""笔记块模型与按块插图的单元测试（不碰网络、不碰大模型）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.notes_edit import (
    Block,
    align_blocks,
    block_hash,
    block_image_files,
    blocks_payload,
    dice_similarity,
    insert_image_after_block,
    match_text,
    parse_blocks,
    remove_image,
)

SAMPLE = """# 课程标题

第一段正文，讲的是 RAG 的检索链路。

第二段正文。

- 列表第一项
    这是列表项的续行，不该被劈断
- 列表第二项

> 一句引用

| 列 A | 列 B |
| --- | --- |
| 1 | 2 |

```python
print("hi")
```

![已有截图](frames/frame_0000_10s.jpg)
"""


def test_parse_blocks_kinds_and_order():
    blocks = parse_blocks(SAMPLE)
    kinds = [block.kind for block in blocks]
    assert kinds == [
        "heading",
        "paragraph",
        "paragraph",
        "list_item",
        "list_item",
        "quote",
        "table",
        "code",
        "image",
    ]
    assert [block.index for block in blocks] == list(range(len(blocks)))


def test_parse_keeps_list_continuation_in_one_block():
    blocks = parse_blocks(SAMPLE)
    item = next(block for block in blocks if "列表第一项" in block.text)
    assert "续行" in item.text
    assert item.text.count("\n") == 1


def test_parse_table_and_code_are_single_blocks():
    blocks = parse_blocks(SAMPLE)
    table = next(block for block in blocks if block.kind == "table")
    assert table.text.count("\n") == 2
    assert table.line_count == 3
    code = next(block for block in blocks if block.kind == "code")
    assert code.text.startswith("```python") and code.text.endswith("```")


def test_match_text_strips_markdown_noise():
    block = Block(0, "paragraph", "**重点**：见 [链接](https://x) 与 `code`", 0, 1)
    assert match_text(block) == "重点：见与code"


def test_dice_similarity_bounds():
    assert dice_similarity("", "") == 0.0
    assert dice_similarity("检索增强生成", "检索增强生成") == 1.0
    assert dice_similarity("检索增强生成", "完全无关的内容") < 0.1
    symmetric = dice_similarity("RAG 的检索链路", "检索链路与 RAG")
    assert symmetric == pytest.approx(dice_similarity("检索链路与 RAG", "RAG 的检索链路"))


def test_align_blocks_picks_matching_segment_in_order():
    segments = [
        SimpleNamespace(text="开场白，介绍今天的课程"),
        SimpleNamespace(text="第一段正文，讲的是 RAG 的检索链路"),
        SimpleNamespace(text="第二段正文"),
        SimpleNamespace(text="列表第一项 这是列表项的续行 不该被劈断"),
    ]
    blocks = parse_blocks(SAMPLE)
    result = align_blocks(blocks, segments)
    assert result[0] is None  # 标题不参与对齐
    assert result[1] is not None and result[1].segment_index == 1
    assert result[2] is not None and result[2].segment_index == 2
    assert result[3] is not None and result[3].segment_index == 3
    assert result[3].score >= 0.25


def test_align_blocks_returns_none_when_nothing_matches():
    blocks = parse_blocks("这是一段模型自己写的总结，原文里没有。")
    result = align_blocks(blocks, [SimpleNamespace(text="毫不相干的字幕")])
    assert result == [None]


def test_insert_image_after_paragraph_adds_blank_line_then_image():
    blocks = parse_blocks(SAMPLE)
    paragraph_index = next(block.index for block in blocks if "第二段正文" in block.text)
    updated = insert_image_after_block(SAMPLE, paragraph_index, "第二段", "shots/shot_1.jpg")
    assert "第二段正文。\n\n![第二段](shots/shot_1.jpg)" in updated
    assert len(parse_blocks(updated)) == len(blocks) + 1


def test_insert_image_after_list_item_uses_four_space_continuation():
    blocks = parse_blocks(SAMPLE)
    item_index = next(block.index for block in blocks if "列表第一项" in block.text)
    updated = insert_image_after_block(SAMPLE, item_index, "续行", "shots/shot_2.jpg")
    assert "    ![续行](shots/shot_2.jpg)" in updated
    reparsed = parse_blocks(updated)
    item = next(block for block in reparsed if "列表第一项" in block.text)
    assert "shot_2.jpg" in item.text  # 图还在同一个列表项块里


def test_insert_image_out_of_range_raises():
    with pytest.raises(IndexError):
        insert_image_after_block("# 只有一块", 5, "x", "y.jpg")


def test_remove_image_only_removes_matching_source():
    text = "段落\n\n![a](shots/a.jpg)\n\n![b](shots/b.jpg)\n"
    updated, removed = remove_image(text, "shots/a.jpg")
    assert removed == 1
    assert "a.jpg" not in updated
    assert "b.jpg" in updated
    assert "\n\n\n" not in updated


def test_block_hash_is_stable_and_discriminates_kind():
    first = Block(0, "paragraph", "同样的文字", 0, 1)
    second = Block(1, "paragraph", "同样的文字", 2, 3)
    other = Block(2, "quote", "同样的文字", 4, 5)
    assert block_hash(first) == block_hash(second)
    assert block_hash(first) != block_hash(other)


def test_blocks_payload_includes_alignment_fields_only_when_matched():
    segments = [SimpleNamespace(text="第一段正文，讲的是 RAG 的检索链路")]
    blocks = parse_blocks(SAMPLE)
    payload = blocks_payload(blocks, align_blocks(blocks, segments))
    matched = [entry for entry in payload if "segment_index" in entry]
    assert matched and matched[0]["index"] == 1
    assert matched[0]["score"] > 0
    assert all({"index", "kind", "hash", "text"} <= set(entry) for entry in payload)

def test_block_image_files_finds_following_images() -> None:
    markdown = "# 标题\n\n- 第一项\n    ![截图](frames/shot_1s.jpg)\n\n下一段\n\n![截图](frames/shot_2s.jpg)\n"
    blocks = parse_blocks(markdown)
    assert block_image_files(markdown, blocks[1]) == ["shot_1s.jpg"]
    assert block_image_files(markdown, blocks[3]) == ["shot_2s.jpg"]
    assert block_image_files(markdown, blocks[0]) == []
