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


# ---- 公文（GB/T 9704）档 -------------------------------------------------


def _gongwen_markdown() -> str:
    return (
        "# 关于开展视频笔记整理工作的通知\n\n"
        "## 工具定位与下载 [00:00-00:19]\n\n"
        "各科室：\n\n"
        "现将有关事项通知如下，正文含 2026 年这个数字与【重点】字样。\n\n"
        "- 无序项目一\n"
        "- 无序项目二\n\n"
        "1. 有序项目一\n\n"
        "> 引用一句话\n\n"
        "## 收尾 [00:19-00:30]\n\n"
        "特此通知。\n"
    )


def test_gongwen_export_uses_statutory_page_and_body_font(tmp_path: Path) -> None:
    """公文版心与正文：上 37mm / 下 35mm / 左 28mm / 右 26mm，正文三号仿宋、28 磅固定行距。"""
    from docx import Document
    from docx.shared import Pt

    from backend.font_check import FONT_ROLES, resolve_font

    data = markdown_to_docx(_gongwen_markdown(), tmp_path, "通知", style="gongwen")
    document = Document(io.BytesIO(data))
    section = document.sections[0]
    assert round(section.top_margin.cm, 1) == 3.7
    assert round(section.bottom_margin.cm, 1) == 3.5
    assert round(section.left_margin.cm, 1) == 2.8
    assert round(section.right_margin.cm, 1) == 2.6

    normal = document.styles["Normal"]
    assert normal.font.size == Pt(16)
    assert normal.paragraph_format.line_spacing.pt == 28

    body_font = resolve_font(FONT_ROLES["gongwen"][0])[0]
    block = _style_block(_styles_xml(data), "Normal")
    assert f'w:eastAsia="{body_font}"' in block, "正文中文字体没写进样式"
    # 「首行缩进 2 字符」必须用 firstLineChars 表达，否则 Word 显示成磅/厘米
    assert "firstLineChars" in block


def test_gongwen_headings_get_statutory_numbers(tmp_path: Path) -> None:
    """大标题居中不编号；`##` 一级标题编号成「一、」，标题上的时间戳不留在正文里。"""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    document = Document(
        io.BytesIO(markdown_to_docx(_gongwen_markdown(), tmp_path, "通知", style="gongwen"))
    )
    headings = [p for p in document.paragraphs if p.style.name.startswith("Heading")]
    assert [p.text for p in headings] == [
        "关于开展视频笔记整理工作的通知",
        "一、工具定位与下载",
        "二、收尾",
    ]
    assert headings[0].style.paragraph_format.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert "00:00" not in "\n".join(p.text for p in document.paragraphs)


def test_gongwen_lists_drop_bullets_but_keep_ordered_numbers(tmp_path: Path) -> None:
    """公文不用项目符号：无序项按正文段落排，有序项保留「1.」起头。"""
    from docx import Document

    document = Document(
        io.BytesIO(markdown_to_docx(_gongwen_markdown(), tmp_path, "通知", style="gongwen"))
    )
    texts = [p.text.strip() for p in document.paragraphs]
    assert "无序项目一" in texts and "无序项目二" in texts
    assert not any(text.startswith(("- ", "* ", "•")) for text in texts)
    assert "1. 有序项目一" in texts


def test_gongwen_toc_takes_its_own_section_and_body_gets_page_numbers(tmp_path: Path) -> None:
    """目录单独一页（正文页码从 1 重新开始），页脚是「— 1 —」形式。"""
    from docx import Document

    document = Document(
        io.BytesIO(
            markdown_to_docx(_gongwen_markdown(), tmp_path, "通知", style="gongwen", toc=True)
        )
    )
    assert len(document.sections) == 2, "目录应单独成节，正文另起一页"
    body_footer_xml = document.sections[-1].footer._element.xml
    assert "— " in body_footer_xml and " PAGE " in body_footer_xml and "—" in body_footer_xml
    toc_section_footer = document.sections[0].footer
    assert toc_section_footer.paragraphs[0].text == "", "目录页不排页码"



# ---- 公式：LaTeX → Word 原生 OMML（Alt+= 可编辑） ----

def _doc_xml(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return archive.read("word/document.xml").decode("utf-8")


def test_formulas_become_native_omml_instead_of_raw_text(tmp_path: Path) -> None:
    """行内与块级公式都要变成 m:oMath，不能留 $...$ 原文。"""
    from docx import Document

    markdown = (
        "# 公式\n\n"
        "行内公式 $x = \\frac{-b \\pm \\sqrt{b^2-4ac}}{2a}$ 结束。\n\n"
        "$$ \\sum_{k=1}^{n} b_{ik} c_{kj} $$\n\n"
        "$$\n"
        "\\begin{aligned} y &= (x+1)^2 \\\\ &= x^2 + 2x + 1 \\end{aligned}\n"
        "$$\n"
    )
    data = markdown_to_docx(markdown, tmp_path, "公式")
    xml = _doc_xml(data)
    assert "<m:oMath" in xml
    assert "<m:oMathPara" in xml, "块级公式要包 m:oMathPara 才按独立公式居中"
    assert "<m:f>" in xml and "<m:rad>" in xml and "<m:nary>" in xml
    text = "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    assert "$" not in text, "公式没被转换时才会留下定界符"
    assert "结束。" in text


def test_gongwen_block_formula_is_centered_and_drops_first_line_indent(tmp_path: Path) -> None:
    """公文正文带 2 字符首行缩进，居中公式不能被它带偏；固定行距会把高公式裁掉。"""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn

    markdown = "# 标题\n\n正文段落。\n\n$$\n\\frac{a}{b} + \\sqrt{c}\n$$\n"
    document = Document(
        io.BytesIO(markdown_to_docx(markdown, tmp_path, "通知", style="gongwen"))
    )
    math_para = next(p for p in document.paragraphs if "oMath" in p._p.xml)
    assert math_para.alignment == WD_ALIGN_PARAGRAPH.CENTER
    ind = math_para._p.pPr.find(qn("w:ind"))
    assert ind is not None and ind.get(qn("w:firstLineChars")) == "0"
    # 固定行距 28 磅会被改掉（变成自动行距）
    assert math_para.paragraph_format.line_spacing != 28


def test_broken_formula_falls_back_to_raw_text(tmp_path: Path) -> None:
    """一条语法坏的公式不能把整篇导出弄挂：回退成原文，其余照常。"""
    from docx import Document

    markdown = "坏公式 $\\frac{a}{$ 与正常公式 $a^2+b^2=c^2$ 并存。\n"
    data = markdown_to_docx(markdown, tmp_path, "回退")
    text = "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    assert "\\frac{a}{" in text
    assert "<m:oMath" in _doc_xml(data), "同一行里另一条正常公式仍应转成 OMML"


def test_unclosed_display_math_stays_as_plain_text(tmp_path: Path) -> None:
    """没有闭合的 $$ 不当公式处理，避免把后面整篇正文吞进公式。"""
    from docx import Document

    data = markdown_to_docx("$$\nx = 1\n\n后面的正文\n", tmp_path, "未闭合")
    assert "<m:oMath" not in _doc_xml(data)
    text = "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    assert "$$" in text and "后面的正文" in text


def test_missing_math_dependency_keeps_raw_text(tmp_path: Path, monkeypatch) -> None:
    """没装 latex2mathml/mathml2omml 时导出照常，只是公式留原文。"""
    from docx import Document

    import backend.docx_export as docx_export

    monkeypatch.setattr(docx_export, "_latex_to_omml", lambda latex: None)
    data = docx_export.markdown_to_docx("公式 $E = mc^2$ 保留。\n", tmp_path, "无依赖")
    text = "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    assert "$E = mc^2$" in text
    assert "<m:oMath" not in _doc_xml(data)
