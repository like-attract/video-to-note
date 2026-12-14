"""把笔记 Markdown 转成 Word (.docx)。

导出入口在 ``main.download_summary_markdown``（``?format=docx``）。这里只做
Markdown → Word 的有损但足够用的转换：标题层级、列表、加粗/斜体/行内代码、
引用、表格、代码块与截图。公式保持 ``$...$`` 原文，Word 自身不解析 KaTeX。

截图路径只认任务目录内的相对引用与 ``/api/image/...``；外部 URL 不联网抓取，
避免导出时把本机网络行为带进产物。
"""
from __future__ import annotations

import base64
import io
import re
from pathlib import Path
from urllib.parse import unquote

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor

MAX_IMAGE_WIDTH = Inches(6.1)
MAX_IMAGE_HEIGHT = Inches(8.2)

BODY_FONT = "微软雅黑"
CODE_FONT = "Consolas"
PAGE_WIDTH_CM = 21.0
PAGE_HEIGHT_CM = 29.7
PAGE_MARGIN_CM = 2.54

# OOXML 对子元素顺序有要求，插入时必须排在这些后继标签之前
_RPR_AFTER_RFONTS = (
    "w:b", "w:bCs", "w:i", "w:iCs", "w:caps", "w:smallCaps", "w:strike", "w:dstrike",
    "w:outline", "w:shadow", "w:emboss", "w:imprint", "w:noProof", "w:snapToGrid",
    "w:vanish", "w:webHidden", "w:color", "w:spacing", "w:w", "w:kern", "w:position",
    "w:sz", "w:szCs", "w:highlight", "w:u", "w:effect", "w:bdr", "w:shd", "w:fitText",
    "w:vertAlign", "w:rtl", "w:cs", "w:em", "w:lang", "w:eastAsianLayout",
    "w:specVanish", "w:oMath", "w:rPrChange",
)
_PPR_AFTER_PBDR = (
    "w:shd", "w:tabs", "w:suppressAutoHyphens", "w:kinsoku", "w:wordWrap",
    "w:overflowPunct", "w:topLinePunct", "w:autoSpaceDE", "w:autoSpaceDN", "w:bidi",
    "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind", "w:contextualSpacing",
    "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection",
    "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle",
    "w:rPr", "w:sectPr", "w:pPrChange",
)
_PPR_AFTER_SHD = _PPR_AFTER_PBDR[1:]
_TCPR_AFTER_SHD = (
    "w:noWrap", "w:tcMar", "w:textDirection", "w:tcFitText", "w:vAlign", "w:hideMark",
    "w:headers", "w:tcPrChange",
)
_TRPR_AFTER_TBLHEADER = (
    "w:tblCellSpacing", "w:jc", "w:hidden", "w:ins", "w:del", "w:trPrChange",
)

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^(\s*)\d+[.)]\s+(.*)$")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_HR_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
_INLINE_RE = re.compile(
    r"(\$\$?[^$\n]+\$\$?)"          # 公式整段保留，避免 $a*b$ 被当成斜体
    r"|!\[([^\]]*)\]\(([^)]+)\)"
    r"|\[([^\]]+)\]\(([^)]+)\)"
    r"|\*\*(.+?)\*\*"
    r"|__(.+?)__"
    r"|`([^`]+)`"
    r"|~~(.+?)~~"
    r"|\*(.+?)\*"
    r"|_(.+?)_",
    re.S,
)


def markdown_to_docx(markdown: str, task_dir: Path, title: str = "") -> bytes:
    document = Document()
    _configure_styles(document)
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip().startswith("```"):
            index = _add_code_block(document, lines, index)
            continue
        table_end = _add_table(document, lines, index, task_dir)
        if table_end is not None:
            index = table_end
            continue
        if _HR_RE.match(line):
            _add_horizontal_rule(document)
            index += 1
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            level = min(4, len(heading.group(1)))
            paragraph = document.add_heading(level=level)
            _add_inline(paragraph, heading.group(2), task_dir)
            index += 1
            continue
        quote = _QUOTE_RE.match(line)
        if quote:
            _add_quote(document, quote.group(1), task_dir)
            index += 1
            continue
        unordered = _UL_RE.match(line)
        ordered = _OL_RE.match(line)
        if unordered or ordered:
            match = unordered or ordered
            text = match.group(2)
            level = len(match.group(1).replace("\t", "  ")) // 2
            style = "List Bullet" if unordered else "List Number"
            try:
                paragraph = document.add_paragraph(style=style)
            except KeyError:
                paragraph = document.add_paragraph()
            paragraph.paragraph_format.space_after = Pt(2)
            if level:
                paragraph.paragraph_format.left_indent = Inches(0.25 + 0.25 * level)
            _add_inline(paragraph, text, task_dir)
            index += 1
            continue
        if line.strip():
            paragraph = document.add_paragraph()
            _add_inline(paragraph, line, task_dir)
        elif document.paragraphs:
            document.add_paragraph()
        index += 1

    if title and not document.paragraphs:
        document.add_heading(title, level=1)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _configure_styles(document: Document) -> None:
    _configure_page(document)
    _pin_document_defaults(document)
    styles = document.styles
    normal = styles["Normal"]
    _set_style_font(normal, BODY_FONT)
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.4
    for name, size, before, after in (
        ("Title", 20, 0, 12),
        ("Heading 1", 16, 14, 8),
        ("Heading 2", 13.5, 12, 6),
        ("Heading 3", 11.5, 10, 4),
        ("Heading 4", 10.5, 8, 3),
    ):
        try:
            style = styles[name]
        except KeyError:
            continue
        _set_style_font(style, BODY_FONT)
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0x1F, 0x1F, 0x1F)
        style.font.bold = True
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)


def _configure_page(document: Document) -> None:
    """A4 + 四边 2.54cm：默认模板是 Letter，中文文档按 A4 打印才对得上页。"""
    for section in document.sections:
        section.page_width = Cm(PAGE_WIDTH_CM)
        section.page_height = Cm(PAGE_HEIGHT_CM)
        section.top_margin = Cm(PAGE_MARGIN_CM)
        section.bottom_margin = Cm(PAGE_MARGIN_CM)
        section.left_margin = Cm(PAGE_MARGIN_CM)
        section.right_margin = Cm(PAGE_MARGIN_CM)


def _pin_document_defaults(document: Document) -> None:
    """docDefaults 里的主题字体同样会盖住样式，必须一起钉死。"""
    doc_defaults = document.styles.element.find(qn("w:docDefaults"))
    if doc_defaults is None:
        return
    rpr_default = doc_defaults.find(qn("w:rPrDefault"))
    if rpr_default is None:
        return
    rpr = rpr_default.find(qn("w:rPr"))
    if rpr is not None:
        _pin_fonts(rpr, BODY_FONT, BODY_FONT)


def _set_style_font(style, family: str) -> None:
    _pin_fonts(style.element.get_or_add_rPr(), family, family)


def _pin_fonts(rpr, latin: str, east_asia: str) -> None:
    """显式钉死字体，并清掉同一处的主题字体属性。

    OOXML 里 ``w:eastAsiaTheme`` 优先于 ``w:eastAsia``：两者并存时 Word 取主题字体。
    python-docx 默认模板的标题样式正好带着 ``majorEastAsia``，而主题里的东亚字体是空的，
    中文于是回落到系统默认（Windows 上常见 MS Gothic，它没有粗体字重，Word 只能合成，
    表现为小标题笔画粗细不均）。正文 Normal 没有主题属性，所以一直是对的。
    """
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = rpr.insert_element_before(OxmlElement("w:rFonts"), *_RPR_AFTER_RFONTS)
    for attribute in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
        fonts.attrib.pop(qn(f"w:{attribute}"), None)
    fonts.set(qn("w:ascii"), latin)
    fonts.set(qn("w:hAnsi"), latin)
    fonts.set(qn("w:eastAsia"), east_asia)
    fonts.set(qn("w:cs"), latin)


def _pin_run_font(run, latin: str, east_asia: str = BODY_FONT) -> None:
    _pin_fonts(run._r.get_or_add_rPr(), latin, east_asia)


def _ensure_p_borders(paragraph):
    ppr = paragraph._p.get_or_add_pPr()
    borders = ppr.find(qn("w:pBdr"))
    if borders is None:
        borders = ppr.insert_element_before(OxmlElement("w:pBdr"), *_PPR_AFTER_PBDR)
    return borders


def _add_left_border(paragraph) -> None:
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), "12")
    left.set(qn("w:space"), "8")
    left.set(qn("w:color"), "BFBFBF")
    _ensure_p_borders(paragraph).append(left)


def _shade_paragraph(paragraph, fill: str) -> None:
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:color"), "auto")
    shading.set(qn("w:fill"), fill)
    ppr = paragraph._p.get_or_add_pPr()
    ppr.insert_element_before(shading, *_PPR_AFTER_SHD)


def _shade_cell(cell, fill: str) -> None:
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:color"), "auto")
    shading.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().insert_element_before(shading, *_TCPR_AFTER_SHD)


def _repeat_header_row(row) -> None:
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    row._tr.get_or_add_trPr().insert_element_before(header, *_TRPR_AFTER_TBLHEADER)


def _add_quote(document: Document, text: str, task_dir: Path) -> None:
    try:
        paragraph = document.add_paragraph(style="Quote")
    except KeyError:
        paragraph = document.add_paragraph()
    paragraph.paragraph_format.left_indent = Inches(0.24)
    paragraph.paragraph_format.space_before = Pt(6)
    paragraph.paragraph_format.space_after = Pt(6)
    _add_left_border(paragraph)
    _add_inline(paragraph, text, task_dir)
    for run in paragraph.runs:
        run.font.color.rgb = RGBColor(0x59, 0x59, 0x59)


def _add_code_block(document: Document, lines: list[str], start: int) -> int:
    """围栏代码块：整段等宽 + 浅灰底；返回围栏结束后的下一行。"""
    index = start + 1
    code_lines: list[str] = []
    while index < len(lines) and not lines[index].strip().startswith("```"):
        code_lines.append(lines[index])
        index += 1
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.left_indent = Inches(0.15)
    paragraph.paragraph_format.space_before = Pt(6)
    paragraph.paragraph_format.space_after = Pt(6)
    paragraph.paragraph_format.line_spacing = 1.15
    _shade_paragraph(paragraph, "F2F2F2")
    run = paragraph.add_run()
    _pin_run_font(run, CODE_FONT)
    run.font.size = Pt(9)
    for line_index, code_line in enumerate(code_lines):
        if line_index:
            run.add_break()
        run.add_text(code_line)
    return index + 1


def _add_table(
    document: Document, lines: list[str], start: int, task_dir: Path
) -> int | None:
    """识别 GFM 管道表格；识别成功时返回表格之后的行号。"""
    header = lines[start]
    if "|" not in header or start + 1 >= len(lines):
        return None
    if not _TABLE_SEPARATOR_RE.match(lines[start + 1]):
        return None
    rows: list[list[str]] = [_split_table_row(header)]
    index = start + 2
    while index < len(lines) and "|" in lines[index] and lines[index].strip():
        rows.append(_split_table_row(lines[index]))
        index += 1
    columns = max(len(row) for row in rows)
    table = document.add_table(rows=len(rows), cols=columns)
    try:
        table.style = "Table Grid"
    except KeyError:
        pass
    for row_index, row in enumerate(rows):
        for column in range(columns):
            cell = table.cell(row_index, column)
            cell.text = ""
            paragraph = cell.paragraphs[0]
            paragraph.paragraph_format.space_after = Pt(0)
            text = row[column] if column < len(row) else ""
            _add_inline(paragraph, text, task_dir, bold_all=row_index == 0)
            if row_index == 0:
                _shade_cell(cell, "F2F2F2")
    _repeat_header_row(table.rows[0])
    return index


def _split_table_row(line: str) -> list[str]:
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|"):
        value = value[:-1]
    return [cell.strip() for cell in value.split("|")]


def _add_horizontal_rule(document: Document) -> None:
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(0)
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "BFBFBF")
    _ensure_p_borders(paragraph).append(bottom)


def _add_inline(
    paragraph, text: str, task_dir: Path, bold_all: bool = False
) -> None:
    position = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > position:
            _add_run(paragraph, text[position : match.start()], bold=bold_all)
        groups = match.groups()
        if groups[0]:  # 公式
            _add_run(paragraph, groups[0], bold=bold_all)
        elif groups[1] is not None and groups[2] is not None:  # 图片
            _add_image(paragraph, groups[1], groups[2], task_dir)
        elif groups[3] is not None and groups[4] is not None:  # 链接
            _add_run(paragraph, groups[3], bold=bold_all)
        elif groups[5] is not None:
            _add_run(paragraph, groups[5], bold=True)
        elif groups[6] is not None:
            _add_run(paragraph, groups[6], bold=True)
        elif groups[7] is not None:
            _add_run(paragraph, groups[7], font="Consolas", size=9)
        elif groups[8] is not None:
            _add_run(paragraph, groups[8], strike=True)
        elif groups[9] is not None:
            _add_run(paragraph, groups[9], italic=True)
        elif groups[10] is not None:
            _add_run(paragraph, groups[10], italic=True)
        else:
            _add_run(paragraph, match.group(0), bold=bold_all)
        position = match.end()
    if position < len(text):
        _add_run(paragraph, text[position:], bold=bold_all)


def _add_run(
    paragraph,
    text: str,
    *,
    bold: bool = False,
    italic: bool = False,
    strike: bool = False,
    font: str | None = None,
    size: float | None = None,
):
    run = paragraph.add_run(text)
    run.bold = bold or None
    run.italic = italic or None
    if strike:
        run.font.strike = True
    if font:
        _pin_run_font(run, font)
    if size:
        run.font.size = Pt(size)
    return run


def _add_image(paragraph, alt: str, target: str, task_dir: Path) -> None:
    image = _resolve_image(target, task_dir)
    if image is None:
        _add_run(paragraph, f"[图片：{alt or target}]", italic=True)
        return
    try:
        stream, width = image
        run = paragraph.add_run()
        if width is not None:
            run.add_picture(stream, width=width)
        else:
            run.add_picture(stream)
        # 截图独占一段时居中，和正文左对齐区分开
        if not paragraph.text.strip():
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    except Exception:
        _add_run(paragraph, f"[图片无法嵌入：{alt or target}]", italic=True)


def _resolve_image(target: str, task_dir: Path):
    """返回 (BinaryIO, width) 或 None；只允许任务目录内的截图与 data URI。"""
    value = unquote(target.strip().strip("<>"))
    if value.startswith("data:image/"):
        try:
            header, payload = value.split(",", 1)
            raw = base64.b64decode(payload)
        except (ValueError, base64.binascii.Error):
            return None
        return _sized_image(io.BytesIO(raw))
    if value.startswith(("http://", "https://")):
        return None
    if value.startswith("/api/image/"):
        value = "frames/" + value.rsplit("/", 1)[-1]
    value = value.replace("\\", "/")
    if value.startswith("./"):
        value = value[2:]
    path = (task_dir / value).resolve()
    try:
        path.relative_to(task_dir.resolve())
    except ValueError:
        return None
    if not path.is_file():
        return None
    return _sized_image(path)


def _sized_image(source):
    try:
        from PIL import Image

        with Image.open(source) as image:
            width, height = image.size
        if hasattr(source, "seek"):
            source.seek(0)
        scale = min(
            float(MAX_IMAGE_WIDTH) / max(1, width),
            float(MAX_IMAGE_HEIGHT) / max(1, height),
            1.0,
        )
        # python-docx 1.2 的 Image.from_file 只认 str 或 file-like，不认 Path
        return (source if hasattr(source, "seek") else str(source)), int(width * scale)
    except Exception:
        # 尺寸读不出来时交给 python-docx 按原始尺寸处理
        if hasattr(source, "seek"):
            source.seek(0)
        return (source if hasattr(source, "seek") else str(source)), None
