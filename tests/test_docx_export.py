import io
import re
import zipfile
from pathlib import Path

from PIL import Image

from backend.docx_export import markdown_to_docx


def _note_markdown() -> str:
    return (
        "# 视频笔记：《测试》\n\n"
        "## 小节一 [00:00-01:00]\n\n"
        "这是**加粗**和*斜体*，还有 `代码` 与公式 $a*b$。\n\n"
        "- 项目一\n"
        "- 项目二\n\n"
        "> 引用一句话\n\n"
        "| 列一 | 列二 |\n"
        "| --- | --- |\n"
        "| 甲 | 乙 |\n\n"
        "![截图 1](./frames/f1.png)\n"
    )


def _styles_xml(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return archive.read("word/styles.xml").decode("utf-8")


def _style_block(styles_xml: str, style_id: str) -> str:
    match = re.search(
        rf'<w:style [^>]*w:styleId="{style_id}".*?</w:style>', styles_xml, re.S
    )
    assert match, f"样式 {style_id} 不在导出的文档里"
    return match.group(0)


def test_markdown_to_docx_keeps_structure_and_embeds_images(tmp_path: Path) -> None:
    frames = tmp_path / "frames"
    frames.mkdir()
    Image.new("RGB", (320, 180), (200, 30, 30)).save(frames / "f1.png")

    data = markdown_to_docx(_note_markdown(), tmp_path, "测试")

    from docx import Document

    document = Document(io.BytesIO(data))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "视频笔记：《测试》" in text
    assert "项目一" in text
    assert "引用一句话" in text
    assert "加粗" in text
    assert document.tables and document.tables[0].cell(1, 0).text == "甲"
    assert len(document.inline_shapes) == 1
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert any(name.startswith("word/media/") for name in archive.namelist())


def test_headings_pin_the_font_instead_of_the_theme(tmp_path: Path) -> None:
    """标题样式里不能残留主题字体属性。

    OOXML 里 ``w:eastAsiaTheme`` 优先于 ``w:eastAsia``，两者并存时 Word 取主题字体；
    默认模板的标题样式正好带着 ``majorEastAsia`` 而主题里的东亚字体是空的，中文于是
    回落到系统默认（Windows 上常见 MS Gothic，它没有粗体字重，Word 只能合成 →
    小标题笔画粗细不均）。正文 Normal 没有主题属性，所以一直是对的。
    """
    styles_xml = _styles_xml(markdown_to_docx(_note_markdown(), tmp_path, "测试"))
    for style_id in ("Normal", "Title", "Heading1", "Heading2", "Heading3", "Heading4"):
        block = _style_block(styles_xml, style_id)
        assert "Theme=" not in block, f"{style_id} 还带着主题字体，中文会回落到系统默认"
        assert "微软雅黑" in block, f"{style_id} 没钉住中文字体"
    defaults = re.search(r"<w:docDefaults>.*?</w:docDefaults>", styles_xml, re.S)
    assert defaults and "Theme=" not in defaults.group(0)


def test_page_is_a4_and_body_is_spaced_for_reading(tmp_path: Path) -> None:
    from docx import Document

    document = Document(io.BytesIO(markdown_to_docx(_note_markdown(), tmp_path, "测试")))
    section = document.sections[0]
    assert round(section.page_width.cm, 1) == 21.0
    assert round(section.page_height.cm, 1) == 29.7
    assert round(section.left_margin.cm, 1) == 2.5
    normal = document.styles["Normal"]
    assert normal.paragraph_format.line_spacing == 1.4
    assert normal.paragraph_format.space_after.pt == 6


def test_quote_and_table_header_carry_their_own_styling(tmp_path: Path) -> None:
    from docx import Document

    data = markdown_to_docx(_note_markdown(), tmp_path, "测试")
    document = Document(io.BytesIO(data))
    quote = next(p for p in document.paragraphs if p.text.strip() == "引用一句话")
    assert quote.paragraph_format.left_indent is not None
    assert all(
        run.font.color.rgb is not None and str(run.font.color.rgb) == "595959"
        for run in quote.runs
    )
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document_xml = archive.read("word/document.xml").decode("utf-8")
    assert "<w:tblHeader" in document_xml, "表头行没设成跨页重复"
    assert "<w:pBdr>" in document_xml, "引用块缺左侧竖线"


def test_docx_export_does_not_fetch_external_images(tmp_path: Path) -> None:
    markdown = "# 笔记\n\n![远程图](https://example.com/x.png)\n"
    data = markdown_to_docx(markdown, tmp_path, "笔记")

    from docx import Document

    document = Document(io.BytesIO(data))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "图片：远程图" in text
    assert not document.inline_shapes


def test_docx_export_ignores_paths_outside_the_task_directory(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside.png"
    Image.new("RGB", (10, 10), (0, 0, 0)).save(outside)
    markdown = f"![越界](../{outside.name})\n"
    data = markdown_to_docx(markdown, tmp_path, "笔记")

    from docx import Document

    document = Document(io.BytesIO(data))
    assert not document.inline_shapes
