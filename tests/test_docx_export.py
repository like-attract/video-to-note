"""Word 导出的结构断言：标题/列表/引用/表格/图片/公文版式/目录域。"""

import io
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from backend import font_check
from backend.docx_export import markdown_to_docx


@pytest.fixture()
def fonts_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """固定"规范字体已装"，让断言不被开发机的字体环境影响。"""
    monkeypatch.setattr(
        font_check,
        "installed_fonts",
        lambda: {"微软雅黑", "Microsoft YaHei", "仿宋_GB2312", "方正小标宋简体", "宋体"},
    )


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


def test_markdown_to_docx_keeps_structure_and_embeds_images(
    tmp_path: Path, fonts_installed: None
) -> None:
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


def test_docx_export_does_not_fetch_external_images(
    tmp_path: Path, fonts_installed: None
) -> None:
    markdown = "# 笔记\n\n![远程图](https://example.com/x.png)\n"
    data = markdown_to_docx(markdown, tmp_path, "笔记")

    from docx import Document

    document = Document(io.BytesIO(data))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "图片：远程图" in text
    assert not document.inline_shapes


def test_docx_export_ignores_paths_outside_the_task_directory(
    tmp_path: Path, fonts_installed: None
) -> None:
    outside = tmp_path.parent / "outside.png"
    Image.new("RGB", (10, 10), (0, 0, 0)).save(outside)
    markdown = f"![越界](../{outside.name})\n"
    data = markdown_to_docx(markdown, tmp_path, "笔记")

    from docx import Document

    document = Document(io.BytesIO(data))
    assert not document.inline_shapes


def test_gongwen_profile_matches_official_letter_format(
    tmp_path: Path, fonts_installed: None
) -> None:
    """公文档：仿宋_GB2312 三号 / 28 磅固定行距 / 首行缩进 2 字符。"""
    data = markdown_to_docx(
        "# 关于工作的通知\n\n各单位：\n\n请认真执行。\n", tmp_path, style="gongwen"
    )

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        styles = archive.read("word/styles.xml").decode("utf-8")
        document_xml = archive.read("word/document.xml").decode("utf-8")

    assert "仿宋_GB2312" in styles, "正文没有用公文规范字体"
    assert 'w:hint="eastAsia"' in styles
    assert 'w:firstLineChars="200"' in styles, "首行缩进不是 2 字符"
    assert 'w:line="560"' in styles and 'w:lineRule="exact"' in styles, "行距不是 28 磅固定值"
    assert 'w:sz w:val="32"' in styles, "正文字号不是三号（16pt）"
    assert 'w:sz w:val="44"' in styles, "标题字号不是二号（22pt）"
    assert 'w:top="2098"' in document_xml, "页边距上边距不是 37mm"


def test_gongwen_falls_back_when_standard_fonts_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没装规范字体时回落到仿宋/宋体，版式参数不变，导出不报错。"""
    monkeypatch.setattr(font_check, "installed_fonts", lambda: {"仿宋", "宋体"})
    data = markdown_to_docx("# 通知\n\n正文。\n", tmp_path, style="gongwen")

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        styles = archive.read("word/styles.xml").decode("utf-8")
    assert "仿宋" in styles
    assert "仿宋_GB2312" not in styles
    assert 'w:firstLineChars="200"' in styles


def test_toc_field_is_inserted_only_when_requested(
    tmp_path: Path, fonts_installed: None
) -> None:
    markdown = "# 标题\n\n正文。\n\n## 小节\n\n小节正文。\n"
    plain = markdown_to_docx(markdown, tmp_path, "标题")
    with zipfile.ZipFile(io.BytesIO(plain)) as archive:
        assert "TOC" not in archive.read("word/document.xml").decode("utf-8")

    data = markdown_to_docx(markdown, tmp_path, "标题", toc=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document_xml = archive.read("word/document.xml").decode("utf-8")
        settings = archive.read("word/settings.xml").decode("utf-8")
    assert "fldChar" in document_xml
    assert "TOC" in document_xml and "2-5" in document_xml
    assert "w:updateFields" in settings
    assert "目录" in document_xml
    # 预填静态条目：打开就能看到，不用先“更新域”
    assert "一、小节" in document_xml or "小节" in document_xml
    assert "w:hyperlink" in document_xml


def test_toc_uses_heading_styles_so_word_can_build_it(
    tmp_path: Path, fonts_installed: None
) -> None:
    markdown = "# 一级标题\n\n## 二级标题\n\n正文。\n"
    data = markdown_to_docx(markdown, tmp_path, "标题", toc=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document_xml = archive.read("word/document.xml").decode("utf-8")
    assert document_xml.count("Heading1") >= 1
    assert "Heading2" in document_xml


_GONGWEN_BODY = (
    "# 视频笔记：测试\n\n"
    "## 【工具定位与下载】 [00:00-00:19]\n\n"
    "### 首次配置\n\n"
    "#### 填写 API\n\n"
    "##### 细节说明\n\n"
    "- 列表项一\n"
    "- **加粗**列表项二\n\n"
    "> 引用段落\n\n"
    "正文段落。\n"
)


def test_gongwen_heading_levels_get_official_numbers_and_fonts(
    tmp_path: Path, fonts_installed: None
) -> None:
    data = markdown_to_docx(_GONGWEN_BODY, tmp_path, style="gongwen")
    from docx import Document

    document = Document(io.BytesIO(data))
    texts = [paragraph.text for paragraph in document.paragraphs]
    assert "一、工具定位与下载" in texts, texts
    assert "（一）首次配置" in texts, texts
    assert "1.填写 API" in texts, texts
    assert "（1）细节说明" in texts, texts
    # 标题里的【】和时间戳不再出现
    assert all("【" not in text and "[00:00" not in text for text in texts)

    title = next(paragraph for paragraph in document.paragraphs if paragraph.text == "视频笔记：测试")
    # 用户要求：大标题用 Word 内置「标题 1」，不再用 Title 样式
    assert title.style.name == "Heading 1"
    assert title.runs and title.runs[0].font.size.pt == 22
    rfonts = title.runs[0]._element.find(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}rPr"
    ).find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}rFonts")
    assert rfonts.get(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}eastAsia"
    ) == "方正小标宋简体"
    # 数字与西文按公文要求用 Times New Roman
    assert rfonts.get(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}ascii"
    ) == "Times New Roman"

    level2 = next(paragraph for paragraph in document.paragraphs if paragraph.text == "一、工具定位与下载")
    assert level2.style.name == "Heading 2"
    level3 = next(paragraph for paragraph in document.paragraphs if paragraph.text == "（一）首次配置")
    assert level3.style.name == "Heading 3"
    level4 = next(paragraph for paragraph in document.paragraphs if paragraph.text == "1.填写 API")
    assert level4.style.name == "Heading 4"
    level5 = next(paragraph for paragraph in document.paragraphs if paragraph.text == "（1）细节说明")
    assert level5.style.name == "Heading 5"


def test_gongwen_inline_code_and_images_keep_body_format(
    tmp_path: Path, fonts_installed: None
) -> None:
    """反引号内容不再渲染成 Consolas；图片段落改成单倍行距，避免被 28 磅固定行距压扁。"""
    frames = tmp_path / "frames"
    frames.mkdir()
    Image.new("RGB", (320, 180), (10, 120, 200)).save(frames / "f1.png")
    markdown = (
        "# 标题\n\n> UP主：张三 · 转写源：`AI字幕`\n\n![截图](./frames/f1.png)\n\n正文。\n"
    )
    data = markdown_to_docx(markdown, tmp_path, style="gongwen")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document_xml = archive.read("word/document.xml").decode("utf-8")
    assert "Consolas" not in document_xml
    assert "AI字幕" in document_xml
    # 图片段落走「图片」样式：单倍行距（auto 240），否则固定 28 磅会把图裁掉
    from docx import Document

    document = Document(io.BytesIO(data))
    style = document.styles["图片"]
    assert style.paragraph_format.line_spacing == 1.0
    for paragraph in document.paragraphs:
        if "<w:drawing>" in paragraph._p.xml:
            assert paragraph.style.name == "图片"


def test_gongwen_lists_become_indented_body_paragraphs_without_bullets(
    tmp_path: Path, fonts_installed: None
) -> None:
    data = markdown_to_docx(_GONGWEN_BODY, tmp_path, style="gongwen")
    from docx import Document

    document = Document(io.BytesIO(data))
    assert all(paragraph.style.name != "List Bullet" for paragraph in document.paragraphs)
    texts = [paragraph.text for paragraph in document.paragraphs]
    assert "列表项一" in texts
    assert "加粗列表项二" in texts
    assert all(not text.startswith(("-", "·", "*")) for text in texts)
    # 引用不再用 Quote 样式，和正文一样缩进两字
    assert all(paragraph.style.name != "Quote" for paragraph in document.paragraphs)
    assert "引用段落" in texts


def test_gongwen_pages_numbered_and_toc_entries_carry_pageref(
    tmp_path: Path, fonts_installed: None
) -> None:
    """公文：目录单独一节、正文页码从 1 起、目录每条带 PAGEREF 页码域。"""
    markdown = "# 标题\n\n## 第一节\n\n正文。\n\n## 第二节\n\n正文。\n"
    data = markdown_to_docx(markdown, tmp_path, style="gongwen", toc=True)
    from docx import Document

    document = Document(io.BytesIO(data))
    assert len(document.sections) == 2
    body = document.sections[1]
    pg_type = body._sectPr.find(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pgNumType"
    )
    assert pg_type is not None and pg_type.get(
        "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}start"
    ) == "1"
    footer_xml = body.footer._element.xml
    assert " PAGE " in footer_xml
    assert "fldSimple" in footer_xml  # WPS 只重算 fldSimple 域
    assert "宋体" in footer_xml and "Times New Roman" in footer_xml
    assert 'w:val="center"' in footer_xml

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document_xml = archive.read("word/document.xml").decode("utf-8")
        settings = archive.read("word/settings.xml").decode("utf-8")
    assert document_xml.count("PAGEREF") >= 2
    assert document_xml.count("fldSimple") >= 2
    # 单面打印：页码居中，不用奇偶页眉
    assert "evenAndOddHeaders" not in settings
    assert "w:updateFields" in settings


def test_gongwen_styles_use_explicit_fonts_not_theme_placeholders(
    tmp_path: Path, fonts_installed: None
) -> None:
    """「修改样式」里不能显示「+中文正文」：Normal/标题 1–5 的 rFonts 不能带主题字体。"""
    data = markdown_to_docx("# 标题\n\n## 小节\n\n正文。\n", tmp_path, style="gongwen")
    from docx import Document

    document = Document(io.BytesIO(data))
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for name in ("Normal", "Heading 1", "Heading 2", "Heading 3", "Heading 4", "Heading 5"):
        style = document.styles[name]
        rpr = style.element.find(ns + "rPr")
        assert rpr is not None, name
        fonts = rpr.find(ns + "rFonts")
        assert fonts is not None, name
        for attribute in ("asciiTheme", "eastAsiaTheme", "hAnsiTheme"):
            assert fonts.get(ns + attribute) is None, f"{name} 仍是主题字体 {attribute}"
        assert fonts.get(ns + "ascii") == "Times New Roman", name
        assert fonts.get(ns + "eastAsia"), name


def test_gongwen_images_get_emu_width_not_pixel_width(
    tmp_path: Path, fonts_installed: None
) -> None:
    """旧实现把像素数当 EMU 传给 add_picture，1600px 的图只有 0.04mm，肉眼看不见。"""
    frames = tmp_path / "frames"
    frames.mkdir()
    Image.new("RGB", (320, 180), (10, 120, 200)).save(frames / "f1.png")

    data = markdown_to_docx(
        "# 通知\n\n## 配图\n\n![截图](./frames/f1.png)\n\n正文。\n",
        tmp_path,
        style="gongwen",
    )
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        document_xml = archive.read("word/document.xml").decode("utf-8")
    import re

    widths = [int(value) for value in re.findall(r'<wp:extent cx="(\d+)"', document_xml)]
    assert widths, "导出的文档里没有图片"
    assert widths[0] > 1_000_000, f"图片宽度仍是像素值：{widths[0]}"


def test_gongwen_image_paragraph_is_centered_and_has_no_spaces(
    tmp_path: Path, fonts_installed: None
) -> None:
    """缩进的图片行不能把行首空格带进正文，且图片段落居中、无首行缩进。"""
    frames = tmp_path / "frames"
    frames.mkdir()
    Image.new("RGB", (320, 180), (10, 120, 200)).save(frames / "f1.png")

    data = markdown_to_docx(
        "# 通知\n\n    ![截图](./frames/f1.png)\n\n正文   多余空格 ，结束。\n",
        tmp_path,
        style="gongwen",
    )
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    document = Document(io.BytesIO(data))
    image_paragraph = None
    for paragraph in document.paragraphs:
        if "<w:drawing>" in paragraph._p.xml:
            image_paragraph = paragraph
    assert image_paragraph is not None
    # 图片段落套专用「图片」样式，样式里设了居中 + 零缩进
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    assert image_paragraph.style.name == "图片"
    assert image_paragraph.style.paragraph_format.alignment == WD_ALIGN_PARAGRAPH.CENTER
    # 缩进两套单位都要清零：Normal 用 firstLineChars=200，只写 firstLine=0 盖不住
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    ind = image_paragraph.style.element.find(ns + "pPr").find(ns + "ind")
    assert ind is not None
    for attr in ("firstLine", "firstLineChars", "left", "leftChars", "right", "rightChars"):
        assert ind.get(ns + attr) == "0", attr
    assert image_paragraph.text.strip() == ""

    texts = [paragraph.text for paragraph in document.paragraphs]
    assert "正文 多余空格，结束。" in texts
