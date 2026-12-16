"""把笔记 Markdown 转成 Word (.docx)。

导出入口在 ``main.download_summary_markdown``（``?format=docx``）。这里只做
Markdown → Word 的有损但足够用的转换：标题层级、列表、加粗/斜体/行内代码、
引用、表格、代码块、截图与公式。公式（``$...$`` / 块级 ``$$...$$``）转成
Word 原生公式 OMML（``<m:oMath>``，Word 里可用 Alt+= 编辑）——转换走纯 Python 的
latex2mathml → mathml2omml，**依赖缺失或公式语法错时回退成原文**，不让一条坏公式
把整篇导出弄挂。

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
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt, RGBColor

from .font_check import FONT_ROLES, resolve_font, resolve_font_name

MAX_IMAGE_WIDTH = Inches(6.1)
MAX_IMAGE_HEIGHT = Inches(8.2)
# 中文文档按 A4 打印排版：默认模板是 Letter，不钉死页面尺寸打印就会对不齐。
PAGE_WIDTH_CM = 21.0
PAGE_HEIGHT_CM = 29.7
PAGE_MARGIN_CM = 2.54
_EMU_PER_PIXEL = 9525  # 96 dpi；EMU = 像素 x 9525
# 公文格式要求：数字与西文统一用 Times New Roman，中文用仿宋/黑体/楷体。
_LATIN_FONT = "Times New Roman"

# 导出样式档位：笔记（默认）/ 公文。
# 公文按党政机关公文格式（GB/T 9704）取常用值：正文仿宋_GB2312 三号、28 磅固定行距、
# 首行缩进两字符、上 37mm 下 35mm 左 28mm 右 26mm；标题方正小标宋二号居中（机器上
# 没装小标宋时 Word 会回落到系统中文标题字体，版式不变）。
STYLE_PROFILES: dict[str, dict] = {
    "note": {
        "name": "note",
        "body_font": "微软雅黑",
        "body_size": 10.5,
        "heading_font": "微软雅黑",
        "heading_sizes": (20, 16, 13.5, 11.5, 10.5),
        "heading_fonts": ("微软雅黑", "微软雅黑", "微软雅黑", "微软雅黑", "微软雅黑"),
        "line_spacing": 1.4,
        "space_after": 6,
        "first_line_indent_chars": 0,
        "margins_mm": None,
    },
    "gongwen": {
        "name": "gongwen",
        "body_font": "仿宋_GB2312",
        "body_size": 16,  # 三号
        "heading_font": "方正小标宋简体",
        "heading_sizes": (22, 16, 16, 16, 16),  # 标题二号小标宋，其余三号
        # 标题层级字体：标题/一、/（一）/1./（1）
        "heading_fonts": ("方正小标宋简体", "黑体", "楷体_GB2312", "仿宋_GB2312", "仿宋_GB2312"),
        "line_spacing": 28,  # 磅，固定值
        "space_after": 0,
        "first_line_indent_chars": 2,
        "margins_mm": (37, 35, 28, 26),  # 上 下 左 右
    },
}

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_UL_RE = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_OL_RE = re.compile(r"^(\s*)\d+[.)]\s+(.*)$")
_QUOTE_RE = re.compile(r"^>\s?(.*)$")
_HR_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
_INLINE_RE = re.compile(
    r"(\$\$?[^$\n]+\$\$?)"          # 公式：转 OMML，避免 $a*b$ 被当成斜体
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


# ---- 公式：LaTeX → OMML（Word 原生公式） ----
# OMML 是 Word 自带公式编辑器（Alt+=）的底层格式：document.xml 里只要是 <m:oMath>，
# Word 就按原生公式渲染、点开可编辑。转换链 latex2mathml（LaTeX→MathML）+
# mathml2omml（MathML→OMML）都是纯 Python 包，不依赖 Office，也不需要 MathType。
_OMML_MATH_NS = 'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'


def _normalize_latex(latex: str) -> str:
    """转换前的兜底归一化。

    - 去掉外层 ``$`` / ``$$`` 定界符与首尾空白；
    - ``aligned`` / ``align`` 环境里的对齐符 ``&``：latex2mathml 会把它原样塞进
      ``<mi>&</mi>``，产出的 MathML 不是合法 XML，mathml2omml 直接抛 SAXParse。
      公式里 ``&`` 只用于对齐，去掉不影响内容（``\\\\`` 换行仍保留）。
    """
    source = (latex or "").strip()
    if source.startswith("$$") and source.endswith("$$") and len(source) > 4:
        source = source[2:-2].strip()
    elif source.startswith("$") and source.endswith("$") and len(source) > 2:
        source = source[1:-1].strip()
    if re.search(r"\\begin\{(?:aligned|align)\*?\}", source):
        source = source.replace("&", "")
    return source


def _latex_to_omml(latex: str) -> str | None:
    """LaTeX → 带命名空间声明的 ``<m:oMath>`` 片段；转不了返回 None（调用方回退原文）。"""
    source = _normalize_latex(latex)
    if not source:
        return None
    try:
        import latex2mathml.converter as _l2m
        import mathml2omml as _m2o
    except Exception:  # 没装依赖（源码跑但没 pip install）时静默回退成原文
        return None
    try:
        mathml = _l2m.convert(source)
        omml = _m2o.convert(mathml)
    except Exception:  # 语法错 / 不支持的命令：一条坏公式不能让整篇导出失败
        return None
    if "<m:oMath" not in omml:
        return None
    # 片段是独立字符串，parse_xml 解析时前缀得自己声明（document 根上的 m 声明用不上）
    return omml.replace("<m:oMath>", f"<m:oMath {_OMML_MATH_NS}>", 1)


def _match_display_math(lines: list[str], start: int) -> tuple[str, int] | None:
    """识别块级公式，返回 (latex 正文, 下一行号)；不是块级公式返回 None。

    支持两种写法：单行 ``$$ x = 1 $$``；多行 ``$$`` / 公式行… / ``$$``
    （首行也可写 ``$$ x = 1``）。没有闭合的 ``$$`` 不当公式，按普通正文走。
    """
    stripped = lines[start].strip()
    if not stripped.startswith("$$"):
        return None
    if len(stripped) > 4 and stripped.endswith("$$"):
        body = stripped[2:-2].strip()
        return (body, start + 1) if body else None
    if stripped != "$$" and stripped.endswith("$$"):
        return None  # 例如 `$$$$`，既不是开也不是闭
    collected: list[str] = []
    first = stripped[2:].strip()
    if first:
        collected.append(first)
    index = start + 1
    while index < len(lines):
        candidate = lines[index].strip()
        if candidate == "$$" or candidate.endswith("$$"):
            tail = "" if candidate == "$$" else candidate[:-2].strip()
            if tail:
                collected.append(tail)
            body = "\n".join(collected).strip()
            return (body, index + 1) if body else None
        collected.append(candidate)
        index += 1
    return None


def _zero_paragraph_indent(paragraph) -> None:
    """段落级首行缩进清零（公文正文带 2 字符首行缩进，居中的公式不能被它带偏）。"""
    ind = paragraph._p.get_or_add_pPr().get_or_add_ind()
    for attr in ("left", "leftChars", "right", "rightChars", "firstLine", "firstLineChars"):
        ind.set(qn(f"w:{attr}"), "0")


def _add_display_math(document, latex: str, gongwen: bool = False) -> bool:
    """块级公式：居中段落 + ``m:oMathPara``（Word 的独立公式段落）。转不了返回 False。"""
    fragment = _latex_to_omml(latex)
    if fragment is None:
        return False
    inner = fragment.replace(f"<m:oMath {_OMML_MATH_NS}>", "<m:oMath>", 1)
    wrapped = (
        f"<m:oMathPara {_OMML_MATH_NS}>"
        '<m:oMathParaPr><m:jc m:val="center"/></m:oMathParaPr>'
        f"{inner}</m:oMathPara>"
    )
    try:
        element = parse_xml(wrapped)
    except Exception:
        return False
    paragraph = document.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _zero_paragraph_indent(paragraph)
    if gongwen:
        # 公文正文是固定行距 28 磅，带分式的公式会被裁掉；公式段落改自动行距
        paragraph.paragraph_format.line_spacing = 1.0
    paragraph._p.append(element)
    return True


def markdown_to_docx(
    markdown: str, task_dir: Path, title: str = "", style: str = "note", toc: bool = False
) -> bytes:
    profile = _resolved_profile(style)
    gongwen = style == "gongwen"
    document = Document()
    _configure_page(document, profile)
    _configure_styles(document, profile, gongwen)
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    plan = _plan_headings(lines, gongwen)
    if toc:
        _add_toc(document, profile, plan, separate_page=gongwen)
    plan_cursor = 0
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip().startswith("```"):
            index = _add_code_block(document, lines, index)
            continue
        math_block = _match_display_math(lines, index)
        if math_block is not None:
            latex, next_index = math_block
            if _add_display_math(document, latex, gongwen=gongwen):
                index = next_index
                continue
            # 转换失败：不吞行，落回下面的普通段落处理（原文照样留在文档里）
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
            entry = plan[plan_cursor] if plan_cursor < len(plan) else None
            plan_cursor += 1
            _add_heading(document, entry, line, task_dir, profile, gongwen)
            index += 1
            continue
        quote = _QUOTE_RE.match(line)
        if quote:
            paragraph = document.add_paragraph() if gongwen else document.add_paragraph(style="Quote")
            _add_inline(paragraph, quote.group(1), task_dir, gongwen=gongwen)
            if not gongwen:
                # 引用块自带左侧竖线与灰色文字，和正文拉开层次
                paragraph.paragraph_format.left_indent = Inches(0.24)
                paragraph.paragraph_format.space_before = Pt(6)
                paragraph.paragraph_format.space_after = Pt(6)
                _add_left_border(paragraph)
                for run in paragraph.runs:
                    run.font.color.rgb = RGBColor(0x59, 0x59, 0x59)
            index += 1
            continue
        unordered = _UL_RE.match(line)
        ordered = _OL_RE.match(line)
        if unordered or ordered:
            if gongwen:
                _add_gongwen_list_item(document, line, task_dir, bool(ordered))
                index += 1
                continue
            match = unordered or ordered
            text = match.group(2)
            level = len(match.group(1).replace("\t", "  ")) // 2
            style_name = "List Bullet" if unordered else "List Number"
            try:
                paragraph = document.add_paragraph(style=style_name)
            except KeyError:
                paragraph = document.add_paragraph()
            if level:
                paragraph.paragraph_format.left_indent = Inches(0.25 + 0.25 * level)
            _add_inline(paragraph, text, task_dir)
            index += 1
            continue
        if not line.strip():
            index += 1
            continue
        paragraph = document.add_paragraph()
        _add_inline(paragraph, line, task_dir, gongwen=gongwen)
        index += 1

    if title and not document.paragraphs:
        document.add_heading(title, level=1)
    if gongwen:
        _append_page_numbers(document)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _resolved_profile(style: str) -> dict:
    """规范字体没装时按候选链回落到替代字体，版式不变、不阻断导出。"""
    profile = dict(STYLE_PROFILES.get(style) or STYLE_PROFILES["note"])
    body_role, heading_role = FONT_ROLES.get(style, FONT_ROLES["note"])
    profile["body_font"], _ = resolve_font(body_role)
    profile["heading_font"], _ = resolve_font(heading_role)
    fonts = tuple(profile.get("heading_fonts") or (profile["heading_font"],) * 5)
    profile["heading_fonts"] = tuple(resolve_font_name(str(name)) for name in fonts)
    return profile


_TOC_INSTR = r'TOC \o "2-5" \h \z \u'
_CN_DIGITS = "一二三四五六七八九十"


def _cn_number(value: int) -> str:
    """1→一、12→十二、21→二十一（公文序号只登记两位数以内）。"""
    if value <= 10:
        return _CN_DIGITS[value - 1]
    if value < 20:
        return "十" + _CN_DIGITS[value - 11]
    tens, ones = divmod(value, 10)
    return _CN_DIGITS[tens - 1] + "十" + (_CN_DIGITS[ones - 1] if ones else "")


def _gongwen_number(level: int, counters: dict[int, int]) -> str:
    """按层级生成公文序号：一、 （一） 1. （1）。"""
    counters[level] = counters.get(level, 0) + 1
    for deeper in [key for key in counters if key > level]:
        del counters[deeper]
    number = counters[level]
    if level == 1:
        return f"{_cn_number(number)}、"
    if level == 2:
        return f"（{_cn_number(number)}）"
    if level == 3:
        return f"{number}."
    return f"（{number}）"


def _clean_gongwen_heading(text: str) -> str:
    """公文标题去掉【】与句尾时间戳：`【工具定位与下载】 [00:00-00:19]` → `工具定位与下载`。"""
    value = re.sub(r"\s*\[[0-9:.\-–—~至 ]+\]\s*$", "", text).strip()
    value = re.sub(r"^【(.*)】$", r"\1", value).strip()
    return value or text


def _plan_headings(lines: list[str], gongwen: bool) -> list[dict]:
    """预扫标题：正文与目录共用同一套序号和书签，避免两处对不上。"""
    plan: list[dict] = []
    counters: dict[int, int] = {}
    in_code = False
    title_seen = False
    for line in lines:
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        match = _HEADING_RE.match(line)
        if not match:
            continue
        depth = len(match.group(1))
        entry = {
            "depth": depth,
            "text": match.group(2).strip(),
            "number": "",
            "level": 0,
            "style_level": 1,
            "bookmark": f"_Toc{len(plan) + 1:04d}",
            "is_title": False,
        }
        if gongwen:
            entry["text"] = _clean_gongwen_heading(entry["text"])
            if depth == 1 and not title_seen:
                entry["is_title"] = True
                entry["level"] = 0
                entry["style_level"] = 1
            else:
                number_level = max(1, min(4, depth - 1))
                entry["level"] = number_level
                # 用户要求：大标题用「标题 1」，一级标题用「标题 2」，依次往下。
                entry["style_level"] = number_level + 1
                entry["number"] = _gongwen_number(number_level, counters)
        else:
            entry["style_level"] = max(1, min(6, depth))
        title_seen = title_seen or depth == 1
        plan.append(entry)
    return plan


def _add_bookmark(paragraph, name: str) -> None:
    bookmark_id = str(abs(hash(name)) % 100000)
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), bookmark_id)
    start.set(qn("w:name"), name)
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), bookmark_id)
    paragraph._p.insert(0, start)
    paragraph._p.append(end)


def _add_heading(document, entry, raw_line: str, task_dir: Path, profile: dict, gongwen: bool) -> None:
    match = _HEADING_RE.match(raw_line)
    depth = len(match.group(1)) if match else 1
    text = match.group(2).strip() if match else ""
    level = max(1, min(6, depth))
    if gongwen and entry is not None:
        style_level = max(1, min(5, int(entry.get("style_level") or 1)))
        paragraph = document.add_heading(level=style_level)
        sizes = tuple(profile["heading_sizes"])
        fonts = tuple(profile["heading_fonts"])
        if entry["is_title"]:
            run = paragraph.add_run(entry["text"])
            _set_run_font(run, str(fonts[0]), Pt(float(sizes[0])), latin=_LATIN_FONT)
            run.bold = False
        else:
            number_run = paragraph.add_run(entry["number"])
            font_index = max(1, min(4, int(entry["level"])))
            _set_run_font(
                number_run,
                str(fonts[font_index]),
                Pt(float(sizes[style_level - 1])),
                latin=_LATIN_FONT,
            )
            number_run.bold = font_index >= 3
            _add_inline(paragraph, entry["text"], task_dir, gongwen=True)
    else:
        paragraph = document.add_heading(level=level)
        _add_inline(paragraph, text, task_dir)
    if entry is not None:
        _add_bookmark(paragraph, entry["bookmark"])


def _add_gongwen_list_item(document, line: str, task_dir: Path, ordered: bool) -> None:
    """公文里的列表不用项目符号：无序项按普通正文段落排，有序项保留「1.」起头。"""
    paragraph = document.add_paragraph()
    if ordered:
        match = re.match(r"^\s*(\d+[.)])\s+(.*)$", line)
        if match:
            run = paragraph.add_run(f"{match.group(1)} ")
            run.bold = False
            _add_inline(paragraph, match.group(2), task_dir, gongwen=True)
            return
    text = re.sub(r"^\s*[-*+]\s+", "", line)
    _add_inline(paragraph, text, task_dir, gongwen=True)


def _add_toc(document: Document, profile: dict, plan: list[dict], separate_page: bool = False) -> None:
    """目录页：域起 + 预填条目（可点跳转）+ 每条右侧页码 + 域结束。

    预填条目里每条页码用 PAGEREF 域指向标题书签，并在域标记上打 dirty，
    Word/WPS 打开时会更新成真实页码；TOC 域本身也在打开时提示更新。
    """
    heading = document.add_paragraph()
    heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
    heading.paragraph_format.space_after = Pt(12)
    run = heading.add_run("目录")
    _set_run_font(run, str(profile["heading_fonts"][0]), Pt(float(profile["heading_sizes"][0])), latin=_LATIN_FONT)
    run.bold = False

    entries = [entry for entry in plan if not entry["is_title"]]
    start_paragraph = document.add_paragraph()
    _append_field_char(start_paragraph, "begin", dirty=True)
    _append_instr_text(start_paragraph, _TOC_INSTR)
    _append_field_char(start_paragraph, "separate")

    spacing = profile["line_spacing"]
    for entry in entries:
        paragraph = document.add_paragraph()
        if isinstance(spacing, (int, float)) and float(spacing) > 3:
            paragraph.paragraph_format.line_spacing = Pt(float(spacing))
        if entry["level"] > 1:
            paragraph.paragraph_format.left_indent = Inches(0.24 * (entry["level"] - 1))
        text = f"{entry['number']}{entry['text']}" if entry["number"] else entry["text"]
        # 右对齐制表位 + 点线，页码落在版心右边缘
        ppr = paragraph._p.get_or_add_pPr()
        tabs = OxmlElement("w:tabs")
        tab = OxmlElement("w:tab")
        tab.set(qn("w:val"), "right")
        tab.set(qn("w:leader"), "dot")
        tab.set(qn("w:pos"), str(int(float(MAX_IMAGE_WIDTH) / 914400 * 1440)))
        tabs.append(tab)
        ppr.append(tabs)

        hyperlink = OxmlElement("w:hyperlink")
        hyperlink.set(qn("w:anchor"), entry["bookmark"])
        link_run = OxmlElement("w:r")
        link_text = OxmlElement("w:t")
        link_text.set(qn("xml:space"), "preserve")
        link_text.text = text
        link_run.append(link_text)
        hyperlink.append(link_run)
        paragraph._p.append(hyperlink)

        _append_tab(paragraph)
        # fldSimple 形式的 PAGEREF：WPS 打开/导出时会重算页码（复杂域写法 WPS 不重算）
        _append_simple_field(
            paragraph,
            f" PAGEREF {entry['bookmark']} \\h ",
            _page_label(entry),
            font_family=str(profile["body_font"]),
            size=float(profile["body_size"]),
        )

    end_paragraph = document.add_paragraph()
    _append_field_char(end_paragraph, "end")
    if separate_page:
        # 目录单独一节：正文从第 1 页重新编号
        body = document.add_section(WD_SECTION.NEW_PAGE)
        pg_num_type = OxmlElement("w:pgNumType")
        pg_num_type.set(qn("w:start"), "1")
        body._sectPr.append(pg_num_type)
    else:
        document.add_page_break()
    _set_update_fields(document)


def _append_page_numbers(document: Document) -> None:
    """公文页码（按单面打印）：页脚居中，格式「— 1 —」，四号宋体。"""
    sections = list(document.sections)
    body = sections[-1]
    _fill_page_footer(body.footer)
    if len(sections) > 1:
        # 目录页不排页码
        footer = sections[0].footer
        footer.is_linked_to_previous = False
        for paragraph in footer.paragraphs:
            paragraph.text = ""
    _set_update_fields(document)


def _fill_page_footer(footer) -> None:
    footer.is_linked_to_previous = False
    paragraph = footer.paragraphs[0]
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    dash = paragraph.add_run("— ")
    _set_run_font(dash, "宋体", Pt(14), latin=_LATIN_FONT)
    _append_simple_field(paragraph, " PAGE ", "1", font_family="宋体", size=14)
    tail = paragraph.add_run(" —")
    _set_run_font(tail, "宋体", Pt(14), latin=_LATIN_FONT)


def _append_simple_field(paragraph, instr: str, value: str, font_family: str | None = None, size: float | None = None):
    """插入 fldSimple 域，并预填结果文本（可指定字体）。

    WPS 只重算 fldSimple 域；用 fldChar 拼的复杂域在 WPS 里会一直显示缓存值。
    """
    run = paragraph.add_run(value)
    if font_family:
        _set_run_font(run, font_family, Pt(size) if size else None, latin=_LATIN_FONT)
    paragraph._p.remove(run._element)
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), instr)
    field.append(run._element)
    paragraph._p.append(field)
    return run


def _page_label(entry: dict) -> str:
    """目录预填页码：有估算就用估算，没有就写 1（打开时会被域重算覆盖）。"""
    value = entry.get("page")
    return str(value) if value else "1"


def _set_update_fields(document: Document) -> None:
    """让 Word/WPS 打开时重算域（页码、目录、PAGEREF）。"""
    settings = document.settings.element
    if settings.find(qn("w:updateFields")) is None:
        update_fields = OxmlElement("w:updateFields")
        update_fields.set(qn("w:val"), "true")
        settings.append(update_fields)


def _append_tab(paragraph) -> None:
    run = OxmlElement("w:r")
    tab = OxmlElement("w:tab")
    run.append(tab)
    paragraph._p.append(run)


def _append_field_text(paragraph, value: str):
    run = paragraph.add_run(value)
    return run


def _append_field_char(paragraph, kind: str, dirty: bool = False) -> None:
    run = OxmlElement("w:r")
    char = OxmlElement("w:fldChar")
    char.set(qn("w:fldCharType"), kind)
    if dirty:
        # 打开文档时让 Word/WPS 自动重算该域（目录页码、PAGEREF 页码）
        char.set(qn("w:dirty"), "true")
    run.append(char)
    paragraph._p.append(run)


def _append_instr_text(paragraph, value: str) -> None:
    run = OxmlElement("w:r")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = value
    run.append(instr)
    paragraph._p.append(run)


def _set_run_font(run, family: str, size=None, latin: str | None = None) -> None:
    rpr = run._element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.append(fonts)
    _strip_theme_attrs(fonts)
    fonts.set(qn("w:eastAsia"), family)
    fonts.set(qn("w:cs"), family)
    # 公文的数字/西文用 Times New Roman，中文仍走 family
    latin_family = latin or family
    fonts.set(qn("w:ascii"), latin_family)
    fonts.set(qn("w:hAnsi"), latin_family)
    if latin:
        fonts.set(qn("w:hint"), "eastAsia")
    if size is not None:
        run.font.size = size


def _configure_styles(document: Document, profile: dict, gongwen: bool = False) -> None:
    styles = document.styles
    normal = styles["Normal"]
    body_font = str(profile["body_font"])
    body_size = float(profile["body_size"])
    # Word 的「修改样式」对话框里会显示「+中文正文/+西文正文」这类主题字体占位；
    # 把 docDefaults 与 Normal 的主题字体属性全部删掉，改写成明确的字体名。
    _strip_theme_fonts_from_defaults(styles, body_font, _LATIN_FONT if gongwen else None, body_size)
    _set_east_asia_font(normal, body_font, latin=_LATIN_FONT if gongwen else None)
    normal.font.size = Pt(body_size)
    normal_format = normal.paragraph_format
    normal_format.space_after = Pt(float(profile["space_after"]))
    spacing = profile["line_spacing"]
    normal_format.line_spacing = Pt(float(spacing)) if isinstance(spacing, (int, float)) and float(spacing) > 3 else spacing
    indent_chars = int(profile.get("first_line_indent_chars") or 0)
    if indent_chars:
        # 公文要求"首行缩进 2 字符"。只写磅值（32pt）在 Word/WPS 里会显示成
        # "1.13 厘米"，跟样式规范对不上；写 w:firstLineChars 才是字符单位，
        # 同时保留 firstLine 磅值兜底，给不认识 chars 的渲染器。
        _set_first_line_indent_chars(normal, indent_chars, body_size)

    heading_sizes = tuple(profile["heading_sizes"])
    heading_fonts = tuple(profile["heading_fonts"])
    if gongwen:
        # 用户口径：大标题用「标题 1」，一级标题「标题 2」，依次到「标题 5」
        names = ("Heading 1", "Heading 2", "Heading 3", "Heading 4", "Heading 5")
    else:
        names = ("Title", "Heading 1", "Heading 2", "Heading 3", "Heading 4")
    for position, (name, size) in enumerate(zip(names, heading_sizes)):
        try:
            style = styles[name]
        except KeyError:
            continue
        font = heading_fonts[position] if position < len(heading_fonts) else str(profile["heading_font"])
        _set_east_asia_font(style, font, latin=_LATIN_FONT if gongwen else None)
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor(0x00, 0x00, 0x00)
        if gongwen:
            # 公文：标题小标宋不加粗，一、黑体，（一）楷体，1./（1）仿宋加粗
            style.font.bold = position >= 3
            style.paragraph_format.space_before = Pt(0)
            style.paragraph_format.space_after = Pt(0)
            style.paragraph_format.line_spacing = Pt(float(profile["line_spacing"]))
            if position == 0:
                style.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
                # 大标题居中、不缩进。标题 1 basedOn Normal，光设居中挡不住 Normal
                # 的「首行缩进 2 字符」(w:firstLineChars)——跟图片样式同样两套单位清零。
                _zero_first_line_indents(style)
            else:
                # 公文各级标题也和正文一样首行缩进两字
                _set_first_line_indent_chars(style, int(profile.get("first_line_indent_chars") or 0), size)
        else:
            style.font.bold = name != "Title"
            style.paragraph_format.space_before = Pt(12 if name != "Title" else 0)
            style.paragraph_format.space_after = Pt(6)

    margins = profile.get("margins_mm")
    if margins:
        from docx.shared import Mm

        top, bottom, left, right = (Mm(value) for value in margins)
        section = document.sections[0]
        section.top_margin = top
        section.bottom_margin = bottom
        section.left_margin = left
        section.right_margin = right

    _ensure_picture_style(document, profile, gongwen)


def _ensure_picture_style(document: Document, profile: dict, gongwen: bool) -> None:
    """单独建一个「图片」样式：居中对齐、零缩进、单倍行距，用户可在样式面板里调。"""
    styles = document.styles
    try:
        picture = styles["图片"]
    except KeyError:
        picture = styles.add_style("图片", WD_STYLE_TYPE.PARAGRAPH)
        picture.base_style = styles["Normal"]
    # styleId 用 ASCII，兼容性最好；显示名仍是「图片」
    picture.element.set(qn("w:styleId"), "Picture")
    picture.quick_style = True
    fmt = picture.paragraph_format
    fmt.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(0)
    fmt.line_spacing = 1.0
    # Normal 用「首行缩进 2 字符」(w:firstLineChars) 设置缩进，光写 firstLine=0 盖不住；
    # WPS/Word 会继续按字符单位取 2 字符，图片段落就被推右。这里把两套单位都显式清零。
    _zero_first_line_indents(picture)


def _zero_first_line_indents(style) -> None:
    """把首行缩进的两套单位一起清零（``w:firstLineChars`` 与 ``w:firstLine``）。

    只写磅值盖不住字符单位：WPS/Word 会继续按 ``firstLineChars`` 取 2 字符。
    左右缩进也一并归零，让这个样式不继承 Normal 的任何水平位移。
    """
    ppr = style.element.get_or_add_pPr()
    for old in ppr.findall(qn("w:ind")):
        ppr.remove(old)
    ind = OxmlElement("w:ind")
    for attr in ("left", "leftChars", "right", "rightChars", "firstLine", "firstLineChars"):
        ind.set(qn(f"w:{attr}"), "0")
    ppr.append(ind)


_THEME_FONT_ATTRS = ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme")


def _strip_theme_attrs(fonts) -> None:
    """删掉 rFonts 上的主题字体引用，否则 Word 样式面板显示「+中文正文」。"""
    for attribute in _THEME_FONT_ATTRS:
        key = qn(attribute)
        if fonts.get(key) is not None:
            del fonts.attrib[key]


def _strip_theme_fonts_from_defaults(styles, east: str, latin: str | None, size: float) -> None:
    """把 styles.xml 的 docDefaults 从主题字体改成明确字体。"""
    defaults = styles.element.find(qn("w:docDefaults"))
    if defaults is None:
        return
    rpr_default = defaults.find(qn("w:rPrDefault"))
    if rpr_default is None:
        return
    rpr = rpr_default.find(qn("w:rPr"))
    if rpr is None:
        rpr = OxmlElement("w:rPr")
        rpr_default.append(rpr)
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.insert(0, fonts)
    fonts.set(qn("w:eastAsia"), east)
    fonts.set(qn("w:cs"), east)
    fonts.set(qn("w:ascii"), latin or east)
    fonts.set(qn("w:hAnsi"), latin or east)
    fonts.set(qn("w:hint"), "eastAsia")
    _strip_theme_attrs(fonts)
    sz = rpr.find(qn("w:sz"))
    if sz is None:
        sz = OxmlElement("w:sz")
        rpr.append(sz)
    sz.set(qn("w:val"), str(int(round(size * 2))))


def _set_east_asia_font(style, family: str, latin: str | None = None) -> None:
    """同时写 ascii/hAnsi/eastAsia/cs 四条 rFonts，避免中文以外的字形回落到主题字体。

    公文模板额外把 ascii/hAnsi 指到 Times New Roman（数字与西文）。
    """
    rpr = style.element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.insert(0, fonts)
    _strip_theme_attrs(fonts)
    fonts.set(qn("w:eastAsia"), family)
    fonts.set(qn("w:cs"), family)
    fonts.set(qn("w:ascii"), latin or family)
    fonts.set(qn("w:hAnsi"), latin or family)
    # hint=eastAsia 让 Word 对中英混排优先按东亚字体取字形
    fonts.set(qn("w:hint"), "eastAsia")
    style.font.name = latin or family


def _set_first_line_indent_chars(style, chars: int, body_size: float) -> None:
    """按"字符"单位写首行缩进（w:firstLineChars），同时给磅值兜底。"""
    ppr = style.element.get_or_add_pPr()
    ind = ppr.find(qn("w:ind"))
    if ind is None:
        ind = OxmlElement("w:ind")
        ppr.append(ind)
    # 1 字符 = 1 个字号的宽度；chars×100 是 Word 的字符单位
    ind.set(qn("w:firstLineChars"), str(int(chars) * 100))
    # 兜底：chars × 字号 × 20 转换成 twips
    ind.set(qn("w:firstLine"), str(int(round(chars * body_size * 20))))


def _configure_page(document: Document, profile: dict) -> None:
    """A4 纸；公文用 GB/T 9704 页边距，普通笔记用四边 2.54cm。"""
    margins = profile.get("margins_mm")
    for section in document.sections:
        section.page_width = Cm(PAGE_WIDTH_CM)
        section.page_height = Cm(PAGE_HEIGHT_CM)
        if margins:
            top, right, bottom, left = (float(value) for value in margins)
            section.top_margin = Cm(top / 10)
            section.bottom_margin = Cm(bottom / 10)
            section.left_margin = Cm(left / 10)
            section.right_margin = Cm(right / 10)
        else:
            section.top_margin = Cm(PAGE_MARGIN_CM)
            section.bottom_margin = Cm(PAGE_MARGIN_CM)
            section.left_margin = Cm(PAGE_MARGIN_CM)
            section.right_margin = Cm(PAGE_MARGIN_CM)


def _ensure_p_borders(paragraph):
    ppr = paragraph._p.get_or_add_pPr()
    borders = ppr.find(qn("w:pBdr"))
    if borders is None:
        borders = OxmlElement("w:pBdr")
        ppr.append(borders)
    return borders


def _add_left_border(paragraph) -> None:
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), "12")
    left.set(qn("w:space"), "8")
    left.set(qn("w:color"), "BFBFBF")
    _ensure_p_borders(paragraph).append(left)


def _shade_cell(cell, fill: str) -> None:
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:color"), "auto")
    shading.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().append(shading)


def _repeat_header_row(row) -> None:
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    row._tr.get_or_add_trPr().append(header)


def _add_code_block(document: Document, lines: list[str], start: int) -> int:
    """围栏代码块：整段等宽 + 浅灰底；返回围栏结束后的下一行。"""
    index = start + 1
    code_lines: list[str] = []
    while index < len(lines) and not lines[index].strip().startswith("```"):
        code_lines.append(lines[index])
        index += 1
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.left_indent = Inches(0.15)
    ppr = paragraph._p.get_or_add_pPr()
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:color"), "auto")
    shading.set(qn("w:fill"), "F2F2F2")
    ppr.append(shading)
    run = paragraph.add_run()
    run.font.name = "Consolas"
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
            text = row[column] if column < len(row) else ""
            _add_inline(paragraph, text, task_dir, bold_all=row_index == 0)
            if row_index == 0:
                # 表头浅灰底 + 跨页重复：长表格翻页后仍能看到列名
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
    ppr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), "BFBFBF")
    borders.append(bottom)
    ppr.append(borders)


def _normalize_spaces(text: str) -> str:
    """清掉 Markdown 里混进来的无意义空格：行首行尾、连续空格、标点前的空格、缩进用的全角空格。"""
    text = text.replace("\u3000", " ")
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+([，。；：、？！）】」』·])", r"\1", text)
    text = re.sub(r"([（【「『])\s+", r"\1", text)
    return text.strip()


def _add_inline(
    paragraph, text: str, task_dir: Path, bold_all: bool = False, gongwen: bool = False
) -> None:
    # 图片行常见的「    ![截图](...)」缩进会变成正文里的 4 个空格，先归一化
    text = _normalize_spaces(text)
    position = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > position:
            _add_run(paragraph, text[position : match.start()], bold=bold_all)
        groups = match.groups()
        if groups[0]:  # 公式
            fragment = _latex_to_omml(groups[0])
            if fragment is not None:
                paragraph._p.append(parse_xml(fragment))
            else:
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
            if gongwen:
                # 公文里反引号内容（如 `AI字幕`）按正文排版，不要 Consolas 等宽字体
                _add_run(paragraph, groups[7], bold=bold_all)
            else:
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
        run.font.name = font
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
        # 图片段落统一套「图片」样式（样式里已设居中、零缩进、单倍行距），
        # 用户也可以在 Word/WPS 的样式面板里直接调这个样式
        try:
            paragraph.style = "图片"
        except KeyError:  # pragma: no cover - 样式缺失时退回直接格式
            paragraph_format = paragraph.paragraph_format
            paragraph_format.line_spacing = 1.0
            paragraph_format.space_before = Pt(0)
            paragraph_format.space_after = Pt(0)
            paragraph_format.first_line_indent = Pt(0)
            paragraph_format.left_indent = Pt(0)
            paragraph_format.right_indent = Pt(0)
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
        # python-docx 的 add_picture(width=) 要 EMU。原实现直接返回像素数，
        # 小于版心的图被当成 1600 EMU（≈0.04mm），导出的公文里"看不到图"。
        width_emu = int(width * _EMU_PER_PIXEL)
        height_emu = int(height * _EMU_PER_PIXEL)
        scale = min(
            float(MAX_IMAGE_WIDTH) / max(1, width_emu),
            float(MAX_IMAGE_HEIGHT) / max(1, height_emu),
            1.0,
        )
        return (source if hasattr(source, "seek") else str(source)), int(width_emu * scale)
    except Exception:
        # 尺寸读不出来时交给 python-docx 按原始尺寸处理
        if hasattr(source, "seek"):
            source.seek(0)
        return (source if hasattr(source, "seek") else str(source)), None
