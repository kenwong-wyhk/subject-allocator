"""Desktop-only F.4 student guidelines. No browser, Office or print driver required.

The caller supplies the public, student-facing content only. One measured layout
drives the browser preview, PDF and native Word paragraphs and tables. Sizes
are printer's points measured from the top left of an A4 portrait sheet.
"""
from __future__ import annotations

import base64
import io
import struct
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

WIDTH, HEIGHT = 595.28, 841.89
MARGIN, TOP, BOTTOM = 40, 26, 783
CONTENT = WIDTH - 2 * MARGIN
NAVY, INK, MUTED = "#053667", "#172B40", "#3B5065"
BAND, TINT, WHITE = "#F1F5F9", "#E0EAF4", "#FFFFFF"
GROUP_RULE, GROUP_RULE_PT = "#476783", 1.0
PORTAL = "https://wyhk-electives-allocator.web.app/"
_ASSETS = Path(__file__).with_name("guideline_assets")
_IMG = {"letterhead": (_ASSETS / "letterhead.png").read_bytes(), "qr": (_ASSETS / "qr.png").read_bytes()}
_DATA_URLS = {k: "data:image/png;base64," + base64.b64encode(v).decode() for k, v in _IMG.items()}

# Widths in 1/1000 em for the PDF base fonts Helvetica and Helvetica Bold,
# WinAnsi codes 32..255. Arial is the metrically compatible Word font.
_METRICS = (
    (
        278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
        556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
        1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
        667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
        333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
        556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584, 761,
        556, 761, 222, 556, 333, 1000, 556, 556, 333, 1000, 667, 333, 1000, 761, 611, 761,
        761, 222, 222, 333, 333, 350, 556, 1000, 333, 1000, 500, 333, 944, 761, 500, 667,
        278, 333, 556, 556, 556, 556, 260, 556, 333, 737, 370, 556, 584, 333, 737, 333,
        400, 584, 333, 333, 333, 556, 537, 278, 333, 333, 365, 556, 834, 834, 834, 611,
        667, 667, 667, 667, 667, 667, 1000, 722, 667, 667, 667, 667, 278, 278, 278, 278,
        722, 722, 778, 778, 778, 778, 778, 584, 778, 722, 722, 722, 722, 667, 667, 611,
        556, 556, 556, 556, 556, 556, 889, 500, 556, 556, 556, 556, 278, 278, 278, 278,
        556, 556, 556, 556, 556, 556, 556, 584, 611, 556, 556, 556, 556, 500, 556, 500,
    ),
    (
        278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278,
        556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 333, 333, 584, 584, 584, 611,
        975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778,
        667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556,
        333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611,
        611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584, 761,
        556, 761, 278, 556, 500, 1000, 556, 556, 333, 1000, 667, 333, 1000, 761, 611, 761,
        761, 278, 278, 500, 500, 350, 556, 1000, 333, 1000, 556, 333, 944, 761, 500, 667,
        278, 333, 556, 556, 556, 556, 280, 556, 333, 737, 370, 556, 584, 333, 737, 333,
        400, 584, 333, 333, 333, 611, 556, 278, 333, 333, 365, 556, 834, 834, 834, 611,
        722, 722, 722, 722, 722, 722, 1000, 722, 667, 667, 667, 667, 278, 278, 278, 278,
        722, 722, 778, 778, 778, 778, 778, 584, 778, 722, 722, 722, 722, 667, 667, 611,
        556, 556, 556, 556, 556, 556, 889, 556, 556, 556, 556, 556, 278, 278, 278, 278,
        611, 611, 611, 611, 611, 611, 611, 584, 611, 611, 611, 611, 611, 556, 611, 556,
    ),
)


def _width(text, size, bold):
    metrics = _METRICS[bold]
    try:
        return sum(metrics[b - 32] for b in text.encode('cp1252')) * size / 1000
    except UnicodeEncodeError:
        return sum(_width(c, size, bold) if c.isascii() else size for c in text)


def _wrap(value, width, size, bold=False):
    """Hard breaks are preserved. Allow a little room for font substitution."""
    lines = []
    available = width * .973
    for paragraph in value.expandtabs(4).split("\n"):
        if _width(paragraph, size, bold) < available:
            lines.append(paragraph)
            continue
        start = len(lines)
        line = ""
        # Keep deliberate spacing after block labels even when their lists wrap.
        for word in paragraph.split(" "):
            candidate = f"{line} {word}" if line else word
            if _width(candidate, size, bold) < available:
                line = candidate
                continue
            if line:
                lines.append(line.rstrip())
            line = ""
            # Even long addresses must stay inside the cell.
            used = 0
            for c in word:
                char_width = _width(c, size, bold)
                if used + char_width > available:
                    lines.append(line)
                    line = ""
                    used = 0
                line += c
                used += char_width
        if start < len(lines) and _width(line, size, bold) < width*.18:
            # Keep a trailing qualifier or abbreviation with its subject.
            left, _, tail = lines[-1].rpartition(" ")
            while left and _width(line, size, bold) < width*.18:
                candidate = f"{tail} {line}"
                if _width(candidate, size, bold) >= available:
                    break
                line, lines[-1] = candidate, left
                left, _, tail = left.rpartition(" ")
        lines.append(line)
    return lines


def _tw(pt):
    return round(pt * 20)


def _paragraph(lines, size, leading, *, bold=False, color=INK, align="left", space=0,
               style="Normal", link=False, page_break=False, hanging=0):
    page = '<w:pageBreakBefore/>' if page_break else ''
    props = (f'<w:pStyle w:val="{style}"/>{page}<w:widowControl w:val="0"/>'
             f'<w:spacing w:before="{_tw(space)}" w:after="0" w:line="{_tw(leading)}" w:lineRule="exact"/>'
             f'<w:ind w:left="{_tw(hanging)}" w:hanging="{_tw(hanging)}"/><w:jc w:val="{align}"/>')
    params = ('<w:b/>' if bold else '') + f'<w:color w:val="{color[1:]}"/><w:sz w:val="{round(2*size)}"/>'
    text = '<w:br/>'.join(f'<w:t xml:space="preserve">{escape(line)}</w:t>' for line in lines)
    run = f'<w:r><w:rPr>{params}</w:rPr>{text}</w:r>'
    if link:
        run = f'<w:hyperlink r:id="portal">{run}</w:hyperlink>'
    return f'<w:p><w:pPr>{props}</w:pPr>{run}</w:p>'


def _image_xml(name, w, h, *, page_break=False):
    cx, cy = round(w * 12700), round(h * 12700)
    ident = 3 if name == "qr" else (2 if page_break else 1)
    alt = "Scan to open the Elective Subject Portal" if name == "qr" else "Wah Yan College Hong Kong"
    new_page = '<w:pageBreakBefore/>' if page_break else ''
    return f'''<w:p><w:pPr>{new_page}<w:spacing w:before="0" w:after="0" w:line="{_tw(h+4)}" w:lineRule="atLeast"/>
<w:jc w:val="center"/><w:rPr><w:sz w:val="2"/></w:rPr></w:pPr>
<w:r><w:rPr><w:sz w:val="2"/></w:rPr><w:drawing>
<wp:inline distT="0" distB="0" distL="0" distR="0">
<wp:extent cx="{cx}" cy="{cy}"/><wp:docPr id="{ident}" name="{name}" descr="{alt}"/>
<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">
<pic:pic><pic:nvPicPr><pic:cNvPr id="{ident}" name="{name}.png"/><pic:cNvPicPr/></pic:nvPicPr>
<pic:blipFill><a:blip r:embed="{name}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>
<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>
<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic>
</a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>'''


def _table_xml(widths, rows, padding=6):
    cols = ''.join(f'<w:gridCol w:w="{_tw(width)}"/>' for width in widths)
    mar = ''.join(f'<w:{edge} w:w="{_tw(padding) if edge in ("left","right") else 0}" w:type="dxa"/>'
                  for edge in ("top", "left", "bottom", "right"))
    return (f'<w:tbl><w:tblPr><w:tblW w:w="{_tw(sum(widths))}" w:type="dxa"/>'
            f'<w:jc w:val="center"/><w:tblLayout w:type="fixed"/><w:tblCellMar>{mar}</w:tblCellMar>'
            f'</w:tblPr><w:tblGrid>{cols}</w:tblGrid>{"".join(rows)}</w:tbl>')


def _cell(width, bg, xml, merge="", align="center", *, group_start=False):
    m = f'<w:vMerge w:val="{merge}"/>' if merge else ''
    # Word measures cell border thickness in eighths of a point.
    border = (f'<w:tcBorders><w:top w:val="single" w:sz="{round(8 * GROUP_RULE_PT)}" '
              f'w:color="{GROUP_RULE[1:]}"/></w:tcBorders>') if group_start else ''
    return (f'<w:tc><w:tcPr><w:tcW w:w="{_tw(width)}" w:type="dxa"/>{m}{border}'
            f'<w:shd w:val="clear" w:fill="{bg[1:]}"/><w:vAlign w:val="{align}"/>'
            f'</w:tcPr>{xml}</w:tc>')


def _row(height, cells, header=False):
    title = '<w:tblHeader/>' if header else ''
    return (f'<w:tr><w:trPr><w:cantSplit/><w:trHeight w:val="{_tw(height)}" w:hRule="atLeast"/>'
            f'{title}</w:trPr>{"".join(cells)}</w:tr>')


@dataclass(frozen=True)
class _Scale:
    body: float
    table: float
    padding: float
    gap: float


# Tighten whitespace first, then reduce type in half-point steps. Never hide
# extra text, spill onto a third page or keep shrinking the type indefinitely.
_SCALES = (_Scale(11, 10, 4.5, 10), _Scale(11, 10, 3, 7),
           _Scale(10.5, 10, 2.5, 6), _Scale(10, 9.5, 2, 5), _Scale(9.5, 9, 1.75, 4))


def _school_year(year):
    return f"{year}–{str(year+1)[-2:]}"


class _Page:
    def __init__(self, number, scale, content):
        self.ops, self.blocks = [], []
        self.scale = scale
        self.y = TOP
        self.number = number
        self.draft = content.get("draft", True)
        logo_width = 494
        logo_height = logo_width * 310 / 2048
        self.image("letterhead", (WIDTH-logo_width)/2, TOP+3, logo_width, logo_height)
        self.blocks.append(_image_xml("letterhead", logo_width, logo_height, page_break=number == 2))
        self.y += logo_height + 4
        first = int(content["year"][:4])
        ref = int(content["referenceYear"][:4])
        entry = _school_year(first+1)
        title = "F.4 Subject Selection Guidelines" if number == 1 else "F.4 Reference Timetable"
        subtitle = (f"F.3 in {_school_year(first)}     •     F.4 entry in {entry}" if number == 1 else
                    f"Reference year {_school_year(ref)}     •     Subject blocks for {entry} may differ")
        self.paragraph(title, 17, bold=True, color="#000000", space=scale.gap, align="center", style="Title")
        self.paragraph(subtitle, 10.5, color=MUTED, space=3, align="center")
        if number == 1:
            self.selection(content)
        else:
            self.timetable(content)
        self.text("Draft for review" if self.draft else "Wah Yan College, Hong Kong",
                  MARGIN, 810, 10, self.draft, "#92341A" if self.draft else MUTED)
        self.text(f"{number} / 2", WIDTH-MARGIN-20, 810, 10, False, MUTED)

    def text(self, text, x, y, size, bold, color):
        self.ops.append(dict(kind="text", text=text, font="Arial", size=size, bold=bold,
                             x=round(x, 2), y=round(y, 2), color=color))

    def image(self, asset, x, y, w, h):
        self.ops.append(dict(kind="image", asset=asset, x=x, y=y, w=w, h=h))

    def lines(self, lines, x, y, width, size, leading, bold, color, align="left", hanging=0):
        for index, line in enumerate(lines):
            x_shift = (width - _width(line, size, bold))/2 if align == "center" else hanging if index else 0
            self.text(line, x + x_shift, y + index*leading + (leading + .72*size)/2, size, bold, color)

    def paragraph(self, text, size, *, bold=False, color=INK, space=0, align="left",
                  style="Normal", hanging=0):
        leading = round(size * 1.25, 1)
        lines = _wrap(text, CONTENT - hanging, size, bold)
        self.y += space
        self.lines(lines, MARGIN, self.y, CONTENT, size, leading, bold, color, align, hanging)
        self.y += len(lines)*leading
        self.blocks.append(_paragraph(lines, size, leading, bold=bold, color=color, align=align,
                                       space=space, style=style, hanging=hanging))

    def heading(self, title):
        self.paragraph(title, self.scale.body+1.5, bold=True, color=NAVY,
                       space=self.scale.gap, style="Heading1")

    def spacer(self, height):
        self.blocks.append(_paragraph([], 1, height))
        self.y += height

    def selection(self, data):
        for i, section in enumerate(data['sections'], 1):
            self.heading(f"{i}    {section['heading']}")
            for para in section["paragraphs"]:
                self.paragraph(para, self.scale.body, space=self.scale.gap*.36)
        self.heading(f"{len(data['sections'])+1}    Selection schedule in Hong Kong time")
        self.spacer(self.scale.gap*.6)
        self.table(["Event", "Date and time", "What you need to do"], data["events"],
                   [112, 145, CONTENT - 257])
        self.paragraph(data["decision"], self.scale.table, color=MUTED, space=self.scale.gap*.75)

    def timetable(self, data):
        self.spacer(self.scale.gap*1.25)
        self.table(["Group", "Subjects and activities", "Periods per cycle"], data["timetable"],
                   [106, CONTENT-204, 98], grouped=True)
        self.heading("Using the Elective Subject Portal")
        self.spacer(self.scale.gap*.55)
        self.portal(data["instructions"])
        self.heading("Questions about subject selection")
        self.paragraph(data["contact"], self.scale.body, space=3)

    def table(self, labels, rows, widths, *, grouped=False):
        size, pad = self.scale.table, self.scale.padding
        leading = round(size * 1.2, 1)
        data = [labels] + list(rows)
        heights, wrapped, spans = [], [], [1]*len(data)
        for i, row in enumerate(data):
            cells = [_wrap(value, width-12, size, not i or j == 0)
                     for j, (value, width) in enumerate(zip(row, widths, strict=True))]
            wrapped.append(cells)
            heights.append(max(map(len, cells[1:] if grouped and i else cells))*leading + 2*pad)
        if grouped:
            # Group adjacent entries, including long category names that span
            # several lines. Allocate enough room even for a one-row category.
            i = 1
            while i < len(data):
                end = i+1
                while end < len(data) and data[end][0] == data[i][0]:
                    spans[end] = 0
                    end += 1
                spans[i] = end-i
                shortage = len(wrapped[i][0])*leading + 2*pad - sum(heights[i:end])
                if shortage > 0:
                    heights[end-1] += shortage
                i = end
        word_rows = []
        for i, cells in enumerate(wrapped):
            group_start = grouped and i > 1 and spans[i] > 0
            x, rendered = MARGIN, []
            for j, (lines, width) in enumerate(zip(cells, widths)):
                span = spans[i] if j == 0 else 1
                bg = NAVY if not i else TINT if grouped and not j else BAND if i % 2 else WHITE
                fg = WHITE if not i else NAVY if not j else INK
                bold = not i or not j
                align = "center" if grouped and j == 2 else "left"
                if span:
                    h = sum(heights[i:i+span])
                    self.ops.append(dict(kind="rect", x=x, y=self.y, w=width, h=h, color=bg))
                    top = self.y + (h - leading*len(lines))/2
                    self.lines(lines, x+6, top, width-12, size, leading, bold, fg, align)
                p = _paragraph(lines if span else [], size, leading, bold=bold, color=fg, align=align)
                merge = "restart" if span > 1 else "continue" if span == 0 else ""
                rendered.append(_cell(width, bg, p, merge, group_start=group_start))
                x += width
            if group_start:
                # Paint over all three cell backgrounds, including the merged label.
                self.ops.append(dict(kind="rect", x=MARGIN, y=self.y - GROUP_RULE_PT / 2,
                                     w=CONTENT, h=GROUP_RULE_PT, color=GROUP_RULE))
            word_rows.append(_row(heights[i], rendered, header=(i==0)))
            self.y += heights[i]
        self.blocks.append(_table_xml(widths, word_rows))

    def portal(self, paragraphs):
        qr = 91
        widths = [qr+12, CONTENT-qr-12]
        top = self.y
        self.image("qr", MARGIN+6, top+2, qr, qr)
        x = MARGIN + widths[0]
        text_blocks = []
        for i, para in enumerate([PORTAL, *paragraphs]):
            size = self.scale.body
            leading = round(size*1.24, 1)
            space = self.scale.gap*.5 if i else 0
            indent = 16 if i else 0
            lines = _wrap(para, widths[1]-indent, size, not i)
            if i:
                lines[0] = f"{i}.   {lines[0]}"
            self.y += space
            color = INK if i else NAVY
            self.lines(lines, x, self.y, widths[1], size, leading, not i, color, hanging=indent)
            self.y += len(lines)*leading
            text_blocks.append(_paragraph(lines, size, leading, bold=not i, color=color,
                                           space=space, link=not i, hanging=indent))
        self.y = max(top + qr+4, self.y)
        cells = [_cell(widths[0], WHITE, _image_xml("qr", qr, qr), align="top"),
                 _cell(widths[1], WHITE, ''.join(text_blocks), align="top")]
        self.blocks.append(_table_xml(widths, [_row(self.y-top, cells)], padding=0))


def _layout(content):
    pages, problems = [], []
    for number in (1, 2):
        for scale in _SCALES:
            page = _Page(number, scale, content)
            if page.y <= BOTTOM:
                break
        if page.y > BOTTOM:
            area = "policy wording or schedule" if number == 1 else "timetable or portal instructions"
            problems.append(f"Page {number} is too long. Shorten the {area} to keep the guide to two A4 pages.")
        pages.append(page)
    return pages, problems


def _pdf_issue(pages):
    for page in pages:
        for op in page.ops:
            try:
                op.get('text', '').encode('cp1252')
            except UnicodeEncodeError as e:
                char = e.object[e.start]
                return (f"The print font cannot display “{char}” on page {page.number}. "
                        "Change that character or export Word and save it as a PDF there.")
    return ""


def build_preview(content):
    """Return compact draw commands. Text y positions are alphabetic baselines."""
    pages, issues = _layout(content)
    pdf_issue = _pdf_issue(pages)
    return dict(width=WIDTH, height=HEIGHT, assets=_DATA_URLS, pages=[p.ops for p in pages],
                overflow=bool(issues), pdfIssue=pdf_issue,
                issues=issues + ([pdf_issue] if pdf_issue else []))


# Both assets are non-interlaced 8-bit RGB PNGs on a white background.
# Their deflated IDAT streams can go straight into PDF using PNG prediction.
def _pdf_image(png):
    width, height, bits, color, _, _, interlace = struct.unpack_from(">IIBBBBB", png, 16)
    if (bits, color, interlace) != (8, 2, 0):
        raise ValueError("Guideline images must be 8-bit RGB PNGs.")
    data, pos = bytearray(), 8
    while pos < len(png):
        length, tag = struct.unpack_from(">I4s", png, pos)
        if tag == b'IDAT':
            data.extend(png[pos+8:pos+8+length])
        pos += 12 + length
    return _stream(data, f"/Type /XObject /Subtype /Image /Width {width} /Height {height} "
                         f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /DecodeParms "
                         f"<< /Predictor 15 /Colors 3 /Columns {width} /BitsPerComponent 8 >>")


def _stream(compressed, options=""):
    return (f"<< {options} /Length {len(compressed)} /Filter /FlateDecode >>\nstream\n".encode()
            + compressed + b"\nendstream")


def _rgb(color):
    return " ".join(f"{int(color[i:i+2],16)/255:.4f}" for i in (1,3,5))


def _pdf_ops(page):
    lines = []
    for op in page.ops:
        x, y = op['x'], HEIGHT - op['y']
        if op['kind'] == "text":
            font = "B" if op["bold"] else "R"
            # Hex strings keep backslashes and parentheses literal.
            text = op['text'].encode('cp1252').hex()
            lines.append(f"BT /{font} {op['size']} Tf {_rgb(op['color'])} rg "
                         f"{x} {y:.2f} Td <{text}> Tj ET")
        else:
            w, h = op["w"], op["h"]
            if op['kind'] == 'image':
                lines.append(f"q {w:.2f} 0 0 {h:.2f} {x:.2f} {y-h:.2f} cm /{op['asset']} Do Q")
            else:
                lines.append(f"{_rgb(op['color'])} rg {x:.2f} {y-h:.2f} {w:.2f} {h:.2f} re f")
    return _stream(zlib.compress("\n".join(lines).encode('ascii')))


def build_pdf(content):
    """Generate two pages using the same metrics and positions as the preview."""
    pages, problems = _layout(content)
    problem = " ".join(problems) or _pdf_issue(pages)
    if problem:
        raise ValueError(problem)
    # Reserve the first two objects for the catalog and page tree.
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    def add(data):
        objects.append(data.encode('ascii') if isinstance(data, str) else data)
        return f"{len(objects)} 0 R"

    fonts = ""
    for key, face in (("R", "Helvetica"), ("B", "Helvetica-Bold")):
        ref = add(f"<< /Type /Font /Subtype /Type1 /BaseFont /{face} /Encoding /WinAnsiEncoding >>")
        fonts += f"/{key} {ref} "
    images = " ".join(f"/{key} {add(_pdf_image(data))}" for key, data in _IMG.items())
    resources = add(f"<< /Font << {fonts} >> /XObject << {images} >> >>")
    refs = []
    for page in pages:
        annot = ""
        if page.number == 2:
            url = next(op for op in page.ops if op.get('text') == PORTAL)
            x, y = url['x'], HEIGHT - url['y']
            rect = f"[{x} {y-3:.2f} {x+_width(PORTAL, url['size'], True):.2f} {y+url['size']:.2f}]"
            link = add(f"<< /Type /Annot /Subtype /Link /Rect {rect} /Border [0 0 0] "
                       f"/A << /S /URI /URI ({PORTAL}) >> >>")
            annot = f"/Annots [{link}]"
        stream = add(_pdf_ops(page))
        refs.append(add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {WIDTH} {HEIGHT}] "
                        f"/Resources {resources} /Contents {stream} {annot} >>"))
    objects[1] = f"<< /Type /Pages /Count 2 /Kids [{' '.join(refs)}] >>".encode()
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = out.tell()
    out.write(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return out.getvalue()


_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
_R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
_MIME = 'application/vnd.openxmlformats-officedocument.wordprocessingml'
_TYPES = f'''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Default Extension="png" ContentType="image/png"/>
<Override PartName="/word/document.xml" ContentType="{_MIME}.document.main+xml"/>
<Override PartName="/word/footer.xml" ContentType="{_MIME}.footer+xml"/>
<Override PartName="/word/styles.xml" ContentType="{_MIME}.styles+xml"/>
</Types>'''
_STYLES = f'''<w:styles xmlns:w="{_W}">
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>
<w:pPr><w:spacing w:before="0" w:after="0"/></w:pPr>
<w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:eastAsia="Microsoft JhengHei"/>
<w:sz w:val="22"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/>
<w:next w:val="Normal"/><w:qFormat/><w:rPr><w:b/><w:sz w:val="34"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>
<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:outlineLvl w:val="0"/></w:pPr>
<w:rPr><w:b/><w:color w:val="{NAVY[1:]}"/><w:sz w:val="24"/></w:rPr></w:style>
</w:styles>'''
_LINKS = f'''<Relationships xmlns="{_REL}">
<Relationship Id="styles" Type="{_R}/styles" Target="styles.xml"/>
<Relationship Id="footer" Type="{_R}/footer" Target="footer.xml"/>
<Relationship Id="letterhead" Type="{_R}/image" Target="media/letterhead.png"/>
<Relationship Id="qr" Type="{_R}/image" Target="media/qr.png"/>
<Relationship Id="portal" Type="{_R}/hyperlink" Target="{PORTAL}" TargetMode="External"/>
</Relationships>'''


def _footer(draft):
    label = "Draft for review" if draft else "Wah Yan College, Hong Kong"
    color = "92341A" if draft else MUTED[1:]
    return f'''<w:ftr xmlns:w="{_W}"><w:p><w:pPr>
<w:tabs><w:tab w:val="right" w:pos="{_tw(CONTENT)}"/></w:tabs></w:pPr>
<w:r><w:rPr><w:b w:val="{int(draft)}"/><w:color w:val="{color}"/><w:sz w:val="20"/></w:rPr>
<w:t>{label}</w:t><w:tab/></w:r>
<w:fldSimple w:instr="PAGE"><w:r><w:t>1</w:t></w:r></w:fldSimple>
<w:r><w:t xml:space="preserve"> / 2</w:t></w:r></w:p></w:ftr>'''


def build_docx(content):
    """Editable Word paragraphs, tables, letterhead, QR and a clickable portal link."""
    pages, problems = _layout(content)
    if problems:
        raise ValueError(" ".join(problems))
    body = ''.join(part for page in pages for part in page.blocks)
    document = f'''<w:document xmlns:w="{_W}" xmlns:r="{_R}"
xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"
xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">
<w:body>{body}<w:sectPr><w:footerReference w:type="default" r:id="footer"/>
<w:pgSz w:w="{_tw(WIDTH)}" w:h="{_tw(HEIGHT)}"/>
<w:pgMar w:top="{_tw(TOP)}" w:bottom="800" w:left="{_tw(MARGIN)}" w:right="{_tw(MARGIN)}"
w:header="240" w:footer="540" w:gutter="0"/></w:sectPr></w:body></w:document>'''
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _TYPES)
        archive.writestr("_rels/.rels", f'<Relationships xmlns="{_REL}"><Relationship Id="doc" '
                         f'Type="{_R}/officeDocument" Target="word/document.xml"/></Relationships>')
        archive.writestr("word/_rels/document.xml.rels", _LINKS)
        archive.writestr("word/styles.xml", _STYLES)
        archive.writestr("word/footer.xml", _footer(pages[0].draft))
        archive.writestr("word/document.xml", document)
        for key, data in _IMG.items():
            archive.writestr(f"word/media/{key}.png", data)
    return out.getvalue()
