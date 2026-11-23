"""Shared McKinsey-style document generator — PPTX / PDF / DOCX / XLSX.

One consistent look across every AI-generated file, wherever it's triggered
from (Projects chat, AI Agent chat, ...): navy/grey/white palette, clean
"action title" headers, a thin accent rule, and a confidentiality footer
with page numbers on every page/slide.
"""
from __future__ import annotations

import io
import os
import re
from datetime import datetime

# ── Palette (hex, no '#') — shared across pptx/pdf/docx colour objects ──────
NAVY        = "0B2545"   # primary — titles, header bands
NAVY_DARK   = "081B33"   # cover banner background
STEEL       = "44546A"   # secondary text (subtitles)
INK         = "1F2937"   # body text
GREY        = "6B7280"   # footer / caption text
GREY_LIGHT  = "E9ECEF"   # table row banding
RULE_GREY   = "D6DBE1"   # hairlines
ACCENT      = "158FCB"   # accent rule / bullet marks
WHITE       = "FFFFFF"

BRAND_LINE = "RPTech India"
CONFIDENTIAL = "CONFIDENTIAL"

# ── PPTX deck themes ─────────────────────────────────────────────────────────
# "default" — a modern, colourful deck (the style most AI assistants produce
# out of the box). "mckinsey" — a strict consulting-deck look, only used when
# the model tags STYLE: mckinsey (i.e. the user explicitly asked for it).
_PPTX_THEMES = {
    "default": {
        "banner_bg": "6D28D9", "banner_accent": "EC4899",
        "title_color": "FFFFFF", "subtitle_color": "E9D8FD",
        "content_title_color": "5B21B6", "accent_bar": "EC4899",
        "bullet_char": "●", "bullet_color": "8B5CF6",
        "body_color": "1F2937", "footer_color": "6B7280", "rule_color": "E5E7EB",
        "key_message": False, "source_line": False,
        "title_size": 40, "content_title_size": 26,
    },
    "mckinsey": {
        "banner_bg": NAVY_DARK, "banner_accent": ACCENT,
        "title_color": "FFFFFF", "subtitle_color": "B9C7D6",
        "content_title_color": NAVY, "accent_bar": ACCENT,
        "bullet_char": "▪", "bullet_color": NAVY,
        "body_color": INK, "footer_color": GREY, "rule_color": RULE_GREY,
        "key_message": True, "source_line": True,
        "title_size": 34, "content_title_size": 22,
    },
}

SAVE_RE = re.compile(r'\[SAVE\s*:\s*([^\]\r\n]{1,120})\]?\s*\n?(.*)', re.DOTALL | re.IGNORECASE)

SAVE_INSTRUCTIONS = """
FILE SAVING — RULES:
NEVER use [SAVE:...] unless the user EXPLICITLY asks to create/save/generate/make a file.
For questions or analysis → reply in chat only, no [SAVE:].
If user says "save that as PDF" → rewrite full content after the tag (never leave it empty).
Always produce deep, complete content — not a skeleton. Go thorough unless asked for "short".

[SAVE:filename.md]   markdown content
[SAVE:filename.txt]  plain text (no # ** ` symbols)
[SAVE:filename.pdf]  # Title / ## Section / - bullet / paragraph
[SAVE:filename.docx] same as PDF format  (.doc also accepted)
[SAVE:filename.csv]  | col | col | / | val | val |  (single table only)

[SAVE:filename.pptx]
TITLE: Specific descriptive title (never "Presentation" or "Overview")
SUBTITLE: Author / date
SLIDE: Slide title stating the key takeaway
BULLET: Full sentence with real specifics — not a short label
BULLET: ...
Use 8–15 slides, 4–6 bullets each. For McKinsey style add "STYLE: mckinsey" after [SAVE:] line, then add KEYMSG: (one-sentence "so what") and optionally SOURCE: per slide.

[SAVE:filename.xlsx]
SHEET: SheetName
CELL: A1 | Title | BOLD | SIZE:14 | BG:0B2545 | COLOR:FFFFFF | CENTER
MERGE: A1:F1
CELL: A2 | Subtitle | ITALIC | SIZE:11 | BG:1F4E79 | COLOR:FFFFFF | CENTER
MERGE: A2:F2
TABLE: 3
| Product | Units | Revenue (₹) | Growth % | Status |
| Laptop  | 1200  | 54000000    | =D{R}/C{R} | Excellent |
| Desktop | 800   | 32000000    | =D{R}/C{R} | Good |
| Total   | =SUM(B4:B5) | =SUM(C4:C5) | =AVERAGE(D4:D5) | |
STYLE: A6:E6 | BOLD | BG:E9ECEF | BORDER:TOP
FORMAT: C4:C6 | INR0
FORMAT: D4:D6 | PCT0
VALIDATE: E4:E50 | list | Excellent,Good,Average,Low
CONDITIONAL: C4:C5 | colorscale
CONDITIONAL: D4:D5 | gt | 1 | C6EFCE | 276221
CONDITIONAL: D4:D5 | lt | 1 | FFC7CE | 9C0006
CHART: column | A3:C5 | Revenue by Product | H2
AUTOFILTER: A3:E5
FREEZE: A4
COL_WIDTH: A:20 | B:10 | C:16 | D:12 | E:14

FORMULA RULE — CRITICAL:
Use {R} in table data-row formulas (NOT total rows) — {R} auto-becomes the correct Excel row.
  data row: =C{R}/B{R}*100  ← correct (each row references itself)
  total row: =SUM(C4:C8)    ← use exact range for totals/averages (no {R})
NEVER write =C4/B4*100 for ALL rows — that always references row 4 regardless of position.

CELL/STYLE options: BOLD ITALIC SIZE:N COLOR:RRGGBB BG:RRGGBB CENTER RIGHT LEFT WRAP BORDER BORDER:THICK BORDER:OUTER BORDER:BOTTOM BORDER:TOP
FORMAT shortcuts: INR INR0 INR_L INR_CR PERCENT PCT0 COMMA DECIMAL DATE DATE_SHORT DATETIME
CHART types: column line pie hbar area stacked
CONDITIONAL: colorscale [r g b] | databar [color] | gt VAL BG FG | lt VAL BG FG | gte VAL BG FG | lte VAL BG FG
VALIDATE: list A,B,C | whole MIN MAX | number MIN | date
Rules: always use =SUM/=IF/=AVERAGE formulas (never hard-code totals); AUTOFILTER+FREEZE on every sheet; CONDITIONAL formatting on every numeric column; MERGE title rows; multiple SHEET: for complex workbooks; Status/Rating columns must always have real text values (Excellent/Good/Average/Low/etc).


"""


# ── PPTX ─────────────────────────────────────────────────────────────────────

def build_pptx(content: str, style: str = "default") -> bytes:
    """Parse slide-structured text and return PPTX bytes.

    style="default" — a modern, colourful deck (what most AI assistants
    produce out of the box). style="mckinsey" — a strict consulting-deck
    look (action titles, key-message callouts, source footnotes), only used
    when the model explicitly tags STYLE: mckinsey.
    """
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN, MSO_AUTO_SIZE

    theme = _PPTX_THEMES.get(style, _PPTX_THEMES["default"])

    def _rgb(hexstr):
        return RGBColor.from_string(hexstr)

    prs = Presentation()
    prs.slide_width  = Inches(13.33)
    prs.slide_height = Inches(7.5)
    blank_layout = prs.slide_layouts[6]

    def _add_text(tf, text, size, bold=False, color=INK, align=PP_ALIGN.LEFT, italic=False, font="Calibri", shrink_to_fit=False):
        tf.word_wrap = True
        if shrink_to_fit:
            tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
        tf.text = ""
        p = tf.paragraphs[0]
        p.alignment = align
        run = p.add_run()
        run.text = text
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.italic = italic
        run.font.color.rgb = _rgb(color)
        run.font.name = font

    def _bar(slide, left, top, width, height, color):
        shp = slide.shapes.add_shape(1, left, top, width, height)
        shp.fill.solid(); shp.fill.fore_color.rgb = _rgb(color); shp.line.fill.background()
        shp.shadow.inherit = False
        return shp

    def _footer(slide, page_no):
        _bar(slide, Inches(0), Inches(7.12), Inches(13.33), Pt(1.2), theme["rule_color"])
        tx = slide.shapes.add_textbox(Inches(0.5), Inches(7.16), Inches(8), Inches(0.3))
        _add_text(tx.text_frame, f"{BRAND_LINE}  |  {CONFIDENTIAL}", 9, color=theme["footer_color"])
        tx2 = slide.shapes.add_textbox(Inches(12.3), Inches(7.16), Inches(0.7), Inches(0.3))
        _add_text(tx2.text_frame, str(page_no), 9, color=theme["footer_color"], align=PP_ALIGN.RIGHT)

    def _clean_md(text):
        text = re.sub(r'\*\*(.+?)\*\*', r'\1', text)
        text = re.sub(r'(?<!\*)\*([^*]+?)\*(?!\*)', r'\1', text)
        text = re.sub(r'`(.+?)`', r'\1', text)
        return text.strip()

    # Parse sections. Models don't always follow the TITLE:/SLIDE:/BULLET: tags
    # exactly (some drift to plain markdown headings/bullets, or free prose) —
    # fall back through progressively looser rules so the deck is never blank.
    lines = content.strip().splitlines()
    title_text, subtitle_text = "Presentation", ""
    slides_data = []
    current = None
    title_set = False
    for line in lines:
        l = line.strip()
        if not l:
            continue
        upper = l.upper()
        if re.match(r'^TITLE\s*:', upper):
            title_text = _clean_md(l[l.index(":") + 1:])
            title_set = True
            continue
        if re.match(r'^SUBTITLE\s*:', upper):
            subtitle_text = _clean_md(l[l.index(":") + 1:])
            continue
        m = re.match(r'^SLIDE\s*\d*\s*:', upper)
        if m:
            current = {"title": _clean_md(l[l.index(":") + 1:]), "bullets": [], "notes": "", "keymsg": "", "source": ""}
            slides_data.append(current)
            continue
        if re.match(r'^BULLET\s*:', upper) and current is not None:
            current["bullets"].append(_clean_md(l[l.index(":") + 1:]))
            continue
        if re.match(r'^KEYMSG\s*:', upper) and current is not None:
            current["keymsg"] = _clean_md(l[l.index(":") + 1:])
            continue
        if re.match(r'^SOURCE\s*:', upper) and current is not None:
            current["source"] = _clean_md(l[l.index(":") + 1:])
            continue
        if re.match(r'^NOTES\s*:', upper) and current is not None:
            current["notes"] = _clean_md(l[l.index(":") + 1:])
            continue

        # Markdown fallback: "## "/"### " starts a new slide, a leading "# "
        # before any slide exists becomes the deck title.
        if l.startswith(("## ", "### ")):
            current = {"title": _clean_md(l.lstrip("#").strip()), "bullets": [], "notes": "", "keymsg": "", "source": ""}
            slides_data.append(current)
            continue
        if l.startswith("# ") and not slides_data and not title_set:
            title_text = _clean_md(l[2:])
            title_set = True
            continue
        if l.startswith("# "):
            current = {"title": _clean_md(l[2:]), "bullets": [], "notes": "", "keymsg": "", "source": ""}
            slides_data.append(current)
            continue

        # Bullet-ish lines (-, *, •, "1.") — and, failing that, any other plain
        # prose line — all become bullets (opening a slide if none is open yet)
        # so free-form text never just gets silently dropped.
        if l.startswith(("- ", "* ", "• ")):
            bullet_text = l[2:].strip()
        elif re.match(r'^\d+\.\s+', l):
            bullet_text = re.sub(r'^\d+\.\s+', '', l)
        else:
            bullet_text = l
        if bullet_text:
            if current is None:
                current = {"title": "", "bullets": [], "notes": "", "keymsg": "", "source": ""}
                slides_data.append(current)
            current["bullets"].append(_clean_md(bullet_text))

    # Last resort — nothing structured was recognized at all: dump every
    # non-empty line onto one slide rather than shipping a near-blank deck.
    if not slides_data:
        body_lines = [_clean_md(l.strip()) for l in lines if l.strip()]
        if body_lines:
            slides_data.append({"title": "Overview", "bullets": body_lines[:15], "notes": "", "keymsg": "", "source": ""})

    # ── Title slide ──────────────────────────────────────────────────────────
    slide = prs.slides.add_slide(blank_layout)
    _bar(slide, Inches(0), Inches(0), Inches(13.33), Inches(4.4), theme["banner_bg"])
    _bar(slide, Inches(0), Inches(4.4), Inches(13.33), Pt(4), theme["banner_accent"])
    tx = slide.shapes.add_textbox(Inches(0.7), Inches(1.9), Inches(11.9), Inches(1.5))
    _add_text(tx.text_frame, title_text, theme["title_size"], bold=True, color=theme["title_color"], shrink_to_fit=True)
    if subtitle_text:
        tx2 = slide.shapes.add_textbox(Inches(0.7), Inches(3.05), Inches(11.9), Inches(0.7))
        _add_text(tx2.text_frame, subtitle_text, 18, color=theme["subtitle_color"])
    date_tx = slide.shapes.add_textbox(Inches(0.7), Inches(6.6), Inches(6), Inches(0.35))
    _add_text(date_tx.text_frame, datetime.now().strftime("%d %B %Y"), 11, color=theme["footer_color"])
    _footer(slide, 1)

    # ── Content slides ───────────────────────────────────────────────────────
    for i, sd in enumerate(slides_data, start=2):
        slide = prs.slides.add_slide(blank_layout)
        tx = slide.shapes.add_textbox(Inches(0.55), Inches(0.35), Inches(12.2), Inches(0.95))
        _add_text(tx.text_frame, sd["title"], theme["content_title_size"], bold=True, color=theme["content_title_color"], shrink_to_fit=True)
        _bar(slide, Inches(0.55), Inches(1.15), Inches(2.2), Pt(2.5), theme["accent_bar"])

        content_top = 1.5
        if theme["key_message"] and sd["keymsg"]:
            box = slide.shapes.add_shape(1, Inches(0.55), Inches(1.4), Inches(12.25), Inches(0.75))
            box.fill.solid(); box.fill.fore_color.rgb = _rgb(GREY_LIGHT)
            box.line.color.rgb = _rgb(theme["accent_bar"]); box.line.width = Pt(0.75)
            box.shadow.inherit = False
            tf = box.text_frame; tf.word_wrap = True; tf.margin_left = Inches(0.18); tf.margin_top = Inches(0.08)
            _add_text(tf, sd["keymsg"], 14, bold=True, italic=True, color=theme["content_title_color"])
            content_top = 2.35

        if sd["bullets"]:
            avail_h = 6.85 - content_top - (0.35 if sd["source"] else 0)
            bx = slide.shapes.add_textbox(Inches(0.75), Inches(content_top), Inches(11.8), Inches(avail_h))
            tf = bx.text_frame
            tf.word_wrap = True
            tf.text = ""
            for idx, b in enumerate(sd["bullets"]):
                p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
                p.space_before = Pt(12)
                bullet_run = p.add_run()
                bullet_run.text = f"{theme['bullet_char']}  "
                bullet_run.font.size = Pt(17)
                bullet_run.font.name = "Calibri"
                bullet_run.font.bold = True
                bullet_run.font.color.rgb = _rgb(theme["bullet_color"])
                text_run = p.add_run()
                text_run.text = b
                text_run.font.size = Pt(17)
                text_run.font.name = "Calibri"
                text_run.font.color.rgb = _rgb(theme["body_color"])
        if theme["source_line"] and sd["source"]:
            sx = slide.shapes.add_textbox(Inches(0.75), Inches(6.75), Inches(11.8), Inches(0.3))
            _add_text(sx.text_frame, sd["source"], 9.5, italic=True, color=theme["footer_color"])
        _footer(slide, i)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


# ── PDF ──────────────────────────────────────────────────────────────────────

def build_pdf(content: str, title: str) -> bytes:
    """Convert markdown-like content to a McKinsey-styled PDF report via reportlab."""
    skip_first_h1 = False
    first_line = next((l.strip() for l in content.splitlines() if l.strip()), "")
    if first_line.startswith("# "):
        title = first_line[2:].strip()
        skip_first_h1 = True
    elif not any(c.isupper() for c in title):
        title = title.title()

    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, HRFlowable, Table, TableStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    _FONT_DIR = "/usr/share/fonts/truetype/dejavu"
    if "DejaVuSans" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("DejaVuSans", os.path.join(_FONT_DIR, "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("DejaVuSans-Bold", os.path.join(_FONT_DIR, "DejaVuSans-Bold.ttf")))
        pdfmetrics.registerFont(TTFont("DejaVuSans-Oblique", os.path.join(_FONT_DIR, "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("DejaVuSans-BoldOblique", os.path.join(_FONT_DIR, "DejaVuSans-Bold.ttf")))
        pdfmetrics.registerFont(TTFont("DejaVuSansMono", os.path.join(_FONT_DIR, "DejaVuSansMono.ttf")))
        pdfmetrics.registerFontFamily("DejaVuSans", normal="DejaVuSans", bold="DejaVuSans-Bold",
                                       italic="DejaVuSans-Oblique", boldItalic="DejaVuSans-BoldOblique")

    C_NAVY      = colors.HexColor(f"#{NAVY}")
    C_NAVY_DARK = colors.HexColor(f"#{NAVY_DARK}")
    C_ACCENT    = colors.HexColor(f"#{ACCENT}")
    C_TINT      = colors.HexColor("#EEF3F7")
    C_INK       = colors.HexColor(f"#{INK}")
    C_GREY      = colors.HexColor(f"#{GREY}")
    C_RULE      = colors.HexColor(f"#{RULE_GREY}")
    PAGE_W, PAGE_H = A4
    BANNER_H = 3.6 * cm
    FOOTER_Y = 1.1 * cm

    def _draw_footer(canv, doc_):
        canv.saveState()
        canv.setStrokeColor(C_RULE)
        canv.setLineWidth(0.6)
        canv.line(2*cm, FOOTER_Y + 0.35*cm, PAGE_W - 2*cm, FOOTER_Y + 0.35*cm)
        canv.setFont("DejaVuSans", 8.5)
        canv.setFillColor(C_GREY)
        canv.drawString(2*cm, FOOTER_Y, f"{BRAND_LINE}  ·  {CONFIDENTIAL}")
        canv.drawRightString(PAGE_W - 2*cm, FOOTER_Y, f"Page {canv.getPageNumber()}")
        canv.restoreState()

    def _first_page(canv, doc_):
        canv.saveState()
        canv.setFillColor(C_NAVY_DARK)
        canv.rect(0, PAGE_H - BANNER_H, PAGE_W, BANNER_H, fill=1, stroke=0)
        canv.setFillColor(C_ACCENT)
        canv.rect(0, PAGE_H - BANNER_H, PAGE_W, 0.12*cm, fill=1, stroke=0)
        canv.setFont("DejaVuSans", 8.5)
        canv.setFillColor(colors.HexColor("#9FB3C8"))
        canv.drawRightString(PAGE_W - 2*cm, PAGE_H - 1.1*cm, CONFIDENTIAL)
        canv.setFillColor(colors.white)
        canv.setFont("DejaVuSans-Bold", 20)
        safe_title = title if len(title) < 70 else title[:67] + "..."
        canv.drawString(2*cm, PAGE_H - 2.1*cm, safe_title)
        canv.setFont("DejaVuSans", 10)
        canv.setFillColor(colors.HexColor("#B9C7D6"))
        canv.drawString(2*cm, PAGE_H - 2.9*cm, f"{BRAND_LINE}  ·  {datetime.now().strftime('%d %B %Y')}")
        canv.restoreState()
        _draw_footer(canv, doc_)

    def _later_pages(canv, doc_):
        canv.saveState()
        canv.setFillColor(C_ACCENT)
        canv.rect(0, PAGE_H - 0.18*cm, PAGE_W, 0.18*cm, fill=1, stroke=0)
        canv.setFont("DejaVuSans", 8.5)
        canv.setFillColor(C_GREY)
        safe_title = title if len(title) < 90 else title[:87] + "..."
        canv.drawString(2*cm, PAGE_H - 0.9*cm, safe_title)
        canv.restoreState()
        _draw_footer(canv, doc_)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4,
                            leftMargin=2*cm, rightMargin=2*cm,
                            topMargin=BANNER_H + 0.9*cm, bottomMargin=2*cm)

    styles = getSampleStyleSheet()
    h1_style = ParagraphStyle("H1", parent=styles["Heading1"], fontName="DejaVuSans-Bold",
                               textColor=C_NAVY, fontSize=17, spaceBefore=14, spaceAfter=8)
    h2_style = ParagraphStyle("H2", parent=styles["Heading2"], fontName="DejaVuSans-Bold",
                               textColor=C_NAVY, fontSize=13.5, spaceBefore=12, spaceAfter=6)
    h3_style = ParagraphStyle("H3", parent=styles["Heading3"], fontName="DejaVuSans-Bold",
                               textColor=C_INK, fontSize=11.5, spaceBefore=8, spaceAfter=4)
    body_style = ParagraphStyle("Body", parent=styles["Normal"], fontName="DejaVuSans",
                                fontSize=10.5, leading=16.5, spaceAfter=6, textColor=C_INK)
    bullet_style = ParagraphStyle("Bullet", parent=body_style, leftIndent=18, bulletIndent=6, spaceAfter=4)
    quote_style = ParagraphStyle("Quote", parent=body_style,
                                 textColor=C_NAVY, fontName="DejaVuSans-Oblique",
                                 leftIndent=4, spaceAfter=4)
    code_style = ParagraphStyle("Code", parent=styles["Code"], fontName="DejaVuSansMono",
                                fontSize=9, leading=13, backColor=colors.HexColor("#F1F3F5"),
                                leftIndent=12, rightIndent=12, spaceAfter=6, textColor=C_INK)

    story = [Spacer(1, 0.2*cm)]
    in_code, code_buf, table_buf = False, [], []

    def flush_code():
        nonlocal code_buf
        if code_buf:
            text = "\n".join(code_buf).replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")
            for cline in text.split("\n"):
                story.append(Paragraph(cline or " ", code_style))
            story.append(Spacer(1, 0.15*cm))
            code_buf = []

    def _inline(text):
        text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text)
        text = re.sub(r'(?<!\*)\*([^*]+?)\*(?!\*)', r'<i>\1</i>', text)
        text = re.sub(r'`(.+?)`', r'<font face="DejaVuSansMono" size="9.5">\1</font>', text)
        return text

    def flush_table():
        nonlocal table_buf
        if not table_buf:
            return
        rows = [r for r in table_buf if not re.match(r'^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$', r)]
        grid = []
        for r in rows:
            cells = [c.strip() for c in r.strip().strip("|").split("|")]
            grid.append([Paragraph(_inline(c), body_style) for c in cells])
        if grid:
            ncols = max(len(r) for r in grid)
            for r in grid:
                while len(r) < ncols:
                    r.append(Paragraph("", body_style))
            t = Table(grid, hAlign="LEFT", colWidths=(PAGE_W - 4*cm) / ncols)
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), C_NAVY),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "DejaVuSans-Bold"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, C_TINT]),
                ("GRID", (0, 0), (-1, -1), 0.5, C_RULE),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(t)
            story.append(Spacer(1, 0.3*cm))
        table_buf = []

    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            if in_code:
                flush_code(); in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            table_buf.append(stripped)
            continue
        elif table_buf:
            flush_table()

        if stripped.startswith("### "):
            story.append(Paragraph(_inline(stripped[4:]), h3_style))
        elif stripped.startswith("## "):
            story.append(Paragraph(_inline(stripped[3:]), h2_style))
        elif stripped.startswith("# "):
            if skip_first_h1:
                skip_first_h1 = False
            else:
                story.append(Paragraph(_inline(stripped[2:]), h1_style))
        elif stripped.startswith(("- ", "* ", "• ")):
            story.append(Paragraph(f"■ {_inline(stripped[2:])}", bullet_style))
        elif re.match(r'^\d+\.\s+', stripped):
            num, rest = stripped.split(".", 1)
            story.append(Paragraph(f"<b>{num}.</b> {_inline(rest.strip())}", bullet_style))
        elif stripped.startswith("> "):
            qt = Table([[Paragraph(_inline(stripped[2:]), quote_style)]], colWidths=(PAGE_W - 4*cm))
            qt.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), C_TINT),
                ("LINEBEFORE", (0, 0), (0, -1), 3, C_ACCENT),
                ("LEFTPADDING", (0, 0), (-1, -1), 12),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]))
            story.append(qt)
            story.append(Spacer(1, 0.15*cm))
        elif stripped in ("---", "***"):
            story.append(Spacer(1, 0.1*cm))
            story.append(HRFlowable(color=C_RULE, thickness=0.75, width="100%"))
            story.append(Spacer(1, 0.25*cm))
        elif stripped == "":
            story.append(Spacer(1, 0.15*cm))
        else:
            story.append(Paragraph(_inline(stripped), body_style))

    flush_code()
    flush_table()
    doc.build(story, onFirstPage=_first_page, onLaterPages=_later_pages)
    return buf.getvalue()


# ── Shared table parsing (XLSX / CSV) ────────────────────────────────────────

def _split_sheets(content: str):
    """Split SHEET:-tagged content into (name, lines) sections. Content with
    no SHEET: tag at all becomes a single default "Sheet1" section."""
    sections = []
    current_name, current_lines = "Sheet1", []
    for line in content.splitlines():
        s = line.strip()
        if s.upper().startswith("SHEET:"):
            if current_lines:
                sections.append((current_name, current_lines))
            current_name = s[6:].strip()[:31] or "Sheet1"
            current_lines = []
        else:
            current_lines.append(line)
    sections.append((current_name, current_lines))
    return sections


_KV_LINE_RE = re.compile(r'^(?:[-*•]\s+|\d+[.)]\s+)?\**([^:*|]{1,80}?)\**\s*:\s*\**\s*(.*?)\s*$')
_SOURCE_TAG_RE = re.compile(r'\s*\[SOURCE:\s*([^\]]*)\]\s*', re.IGNORECASE)

def _text_lines_to_table(lines: list) -> list:
    """Turn prose/bullet lines into markdown table lines for a sheet: "Label: value"
    bullets become a row each, a heading becomes a section row, and a trailing
    [SOURCE: ...] tag goes into its own column. Empty input stays empty."""
    rows, has_source = [], False
    for line in lines:
        s = line.strip()
        if not s or set(s) <= set("-=*_#"):
            continue
        source = ""
        m = _SOURCE_TAG_RE.search(s)
        if m:
            source, has_source = m.group(1).strip(), True
            s = _SOURCE_TAG_RE.sub(" ", s).strip()
        if s.startswith("#"):
            rows.append([s.lstrip("#").strip().strip("*"), "", source])
            continue
        kv = _KV_LINE_RE.match(s)
        if kv and kv.group(1).strip():
            rows.append([kv.group(1).strip(), kv.group(2).strip().strip("*").strip(), source])
        else:
            rows.append([re.sub(r'^[-*•]\s+', '', s).replace("**", ""), "", source])
    if not rows:
        return []
    width = 3 if has_source else 2
    cell = lambda v: v.replace("|", "/")
    out = ["| " + " | ".join(["Field", "Value", "Source"][:width]) + " |"]
    out += ["| " + " | ".join(cell(v) for v in r[:width]) + " |" for r in rows]
    return out


_PLACEHOLDER_TEXT_RE = re.compile(
    r'\.{2,}|…|\bmore\s+rows?\b|\bmore\s+records?\b|\bmore\s+entries\b|'
    r'\band\s+so\s+on\b|\betc\.?\b|\bcontinu(?:e|ing|es)\b|\btruncated\b',
    re.IGNORECASE)

def _is_placeholder_row(row: list) -> bool:
    """True for a row that's model meta-commentary about the table rather
    than real data — either every filled cell is a bare ellipsis ("...",
    "…"), or the row is mostly blank with a lone cell describing truncation
    (e.g. "... (23989 more rows) ..."). Models commonly add one of these to
    a short sample to mean "the pattern continues", but it is never real
    data. Must be filtered out unconditionally, not only when row-count
    expansion is active: cycling it into a template pool
    (_expand_rows_to_count) would otherwise inject that placeholder text
    into a fraction of every generated row — confirmed directly twice: 500
    of 3000 rows came out as bare "...", and separately a lone "... (23989
    more rows) ..." row (mostly blank otherwise) became real output data.
    A real data row wouldn't ALSO contain this kind of phrasing, so pairing
    "mostly blank" with the placeholder-text match avoids flagging a
    genuine row that's just sparse in a few optional columns."""
    non_empty = [str(c) for c in row if c and str(c).strip()]
    if not non_empty:
        return False
    if all(re.fullmatch(r'\.{2,}|…+', c.strip()) for c in non_empty):
        return True
    mostly_blank = len(non_empty) <= max(1, len(row) // 2)
    return mostly_blank and any(_PLACEHOLDER_TEXT_RE.search(c) for c in non_empty)

def _extract_table_rows(lines: list) -> list:
    """Turn a block of lines into row/cell data, tolerating whatever loose
    format the model actually used instead of only the requested markdown
    pipe-table — models don't always follow SAVE_INSTRUCTIONS exactly, and a
    strict-only parser here (unlike the PDF/DOCX/PPTX builders, which all fall
    back to plain text) used to silently produce a blank sheet."""
    rows = []
    for line in lines:
        s = line.strip()
        if not (s.startswith("|") and s.endswith("|")):
            continue
        if re.match(r'^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$', s):
            continue
        rows.append([c.strip() for c in s.strip("|").split("|")])

    if not rows:
        non_empty = [l.strip() for l in lines if l.strip()]
        if non_empty and all("," in l for l in non_empty):
            rows = [[c.strip() for c in l.split(",")] for l in non_empty]
        elif non_empty and all(":" in l for l in non_empty):
            rows = [[c.strip() for c in l.split(":", 1)] for l in non_empty]
        else:
            rows = [[l] for l in non_empty]

    if len(rows) > 1:
        # rows[0] is the header — never filtered, only data rows (rows[1:]) are checked.
        rows = [rows[0]] + [r for r in rows[1:] if not _is_placeholder_row(r)]
    return rows


# ── Bulk row-count requests ──────────────────────────────────────────────────
# An LLM asked to hand-type a large table (e.g. "3000+ simulated records") is
# unreliable no matter how explicit the instruction — confirmed directly: even
# an unambiguous "generate exactly 3000 rows, not fewer" prompt came back with
# only 11. The model IS reliably good at inventing a small, varied sample and
# stating column types/patterns; it just can't be trusted to retype that
# pattern thousands of times. So the row COUNT is handled deterministically in
# code instead — the model's own sample rows become a template that gets
# cycled and varied to reach the requested count.

_ROW_COUNT_RE = re.compile(
    r'\b(\d{2,6})\s*\+?\s*(?:simulated\s+|dummy\s+|sample\s+|test\s+|fake\s+)?'
    r'(?:rows?|records?|entries|line\s*items?)\b', re.IGNORECASE)

def _extract_requested_row_count(user_text: str):
    """Pull an explicit target row/record count out of the user's own request
    (e.g. "3000+ rows", "500 sample records"). None if no such count is
    stated, or it's outside a sane range — a plain follow-up question
    shouldn't accidentally trigger row-count expansion."""
    if not user_text:
        return None
    m = _ROW_COUNT_RE.search(user_text)
    if not m:
        return None
    n = int(m.group(1))
    return n if 20 <= n <= 200_000 else None

def _vary_value(val: str, i: int) -> str:
    """Nudge the LAST number embedded in a cell value by an amount tied to
    the cycle index `i`, so a row reused from the template pool isn't a
    byte-identical duplicate of an earlier one. A value with no number in it
    (e.g. a categorical field like "Open"/"Closed Lost") is left as-is —
    repeating the same few categorical values across rows is exactly what
    real simulated/test data looks like, it's only numeric/ID-like fields
    that need to look distinct row to row.

    The LAST match, not the first: an ID/phone/suffix-style number is almost
    always trailing (e.g. "555-0001", "John Doe 1") — varying the first
    number instead would eat into a leading prefix like a phone area code
    and produce a mangled-looking value instead of a plausible variant."""
    matches = list(re.finditer(r'\d+', val))
    if not matches:
        return val
    m = matches[-1]
    new_num = int(m.group()) + i * 7 + 1
    return val[:m.start()] + str(new_num) + val[m.end():]

def _expand_rows_to_count(rows: list, target: int) -> list:
    """rows[0] is the header, rows[1:] the model's own sample data rows.
    Cyclically reuses those sample rows as a template, varying embedded
    numbers, until there are `target` data rows total. A no-op if the model
    already met or exceeded the target, or gave no sample rows to work from
    (nothing to build a pattern from in that case)."""
    header, data = rows[0], rows[1:]
    if not data or len(data) >= target:
        return rows
    pool_size = len(data)
    out = list(data)
    i = pool_size
    while len(out) < target:
        template = data[i % pool_size]
        out.append([_vary_value(v, i) for v in template])
        i += 1
    return [header] + out


# ── XLSX ─────────────────────────────────────────────────────────────────────

def build_xlsx(content: str, target_rows: int = None) -> bytes:
    """Full-featured XLSX builder: styled cells, merged headers, formulas,
    conditional formatting, charts, multiple sheets, auto-filter, freeze panes."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter, column_index_from_string
    from openpyxl.chart import BarChart, LineChart, PieChart, AreaChart, Reference
    from openpyxl.formatting.rule import ColorScaleRule, DataBarRule, CellIsRule
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    wb.remove(wb.active)
    used_names = set()

    # ── Number format aliases ─────────────────────────────────────────────────
    _FMT = {
        "INR":          '₹#,##0.00',
        "INR0":         '₹#,##0',
        "CURRENCY_INR": '₹#,##0.00',
        "CURRENCY":     '₹#,##0.00',
        "RUPEE":        '₹#,##0.00',
        "INR_K":        '₹#,##0.00,"K"',
        "INR_L":        '₹#,##0.00,,"L"',
        "INR_CR":       '₹#,##0.00,,,"Cr"',
        "PERCENT":      '0.00%',
        "PCT":          '0.00%',
        "PCT0":         '0%',
        "COMMA":        '#,##0',
        "NUMBER":       '#,##0',
        "DECIMAL":      '#,##0.00',
        "DATE":         'DD-MMM-YYYY',
        "DATE_SHORT":   'DD/MM/YYYY',
        "DATE_LONG":    'DD MMMM YYYY',
        "TIME":         'HH:MM:SS',
        "DATETIME":     'DD-MMM-YYYY HH:MM',
        "TEXT":         '@',
    }

    def _fmt_str(key):
        return _FMT.get(key.strip().upper(), key.strip())

    # ── Borders ───────────────────────────────────────────────────────────────
    _THIN   = Side(style="thin")
    _MEDIUM = Side(style="medium")
    _THICK  = Side(style="thick")

    def _hex(c):
        return c.strip().lstrip("#").upper()

    def _parse_ref(ref):
        m = re.match(r"([A-Za-z]+)(\d+)", ref.strip())
        if not m:
            return None, None
        return int(m.group(2)), column_index_from_string(m.group(1).upper())

    def _cast(v, row_num=None):
        v = v.strip() if isinstance(v, str) else v
        if isinstance(v, str) and v.startswith("="):
            if row_num is not None:
                v = re.sub(r"\{R\}", str(row_num), v)
            return v
        try:
            if re.match(r"^-?\d+$", str(v)):
                return int(v)
            if re.match(r"^-?\d+\.\d+$", str(v)):
                return float(v)
        except Exception:
            pass
        return v

    def _apply_styles(cell, parts):
        fk, ak, fill, border, fmt = {}, {}, None, None, None
        for p in parts:
            u = p.strip().upper()
            if u == "BOLD":
                fk["bold"] = True
            elif u == "ITALIC":
                fk["italic"] = True
            elif u.startswith("SIZE:"):
                try:
                    fk["size"] = int(u[5:])
                except ValueError:
                    pass
            elif u.startswith("COLOR:"):
                fk["color"] = _hex(p[6:])
            elif u.startswith("BG:"):
                bg = _hex(p[3:])
                fill = PatternFill(start_color=bg, end_color=bg, fill_type="solid")
            elif u in ("CENTER", "CENTRE"):
                ak["horizontal"] = "center"
            elif u == "RIGHT":
                ak["horizontal"] = "right"
            elif u == "LEFT":
                ak["horizontal"] = "left"
            elif u == "WRAP":
                ak["wrap_text"] = True
            elif u == "VCENTER":
                ak["vertical"] = "center"
            # ── Borders ──────────────────────────────────────────────────────
            elif u in ("BORDER", "BORDER:THIN", "BORDER:ALL"):
                border = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
            elif u in ("BORDER:THICK", "BORDER:MEDIUM"):
                border = Border(left=_MEDIUM, right=_MEDIUM, top=_MEDIUM, bottom=_MEDIUM)
            elif u == "BORDER:BOTTOM":
                border = Border(bottom=_THIN)
            elif u == "BORDER:TOP":
                border = Border(top=_THIN)
            elif u == "BORDER:OUTER":
                border = Border(left=_MEDIUM, right=_MEDIUM, top=_MEDIUM, bottom=_MEDIUM)
            # ── Number formats ────────────────────────────────────────────────
            elif u.startswith("FMT:"):
                fmt = _fmt_str(p[4:])
            elif u.startswith("FORMAT:"):
                fmt = _fmt_str(p[7:])
        if fk:
            cell.font = Font(**fk)
        if fill:
            cell.fill = fill
        if ak:
            cell.alignment = Alignment(**ak)
        if border:
            cell.border = border
        if fmt:
            cell.number_format = fmt

    def _write(ws, ref, value, style_parts=None):
        row, col = _parse_ref(ref)
        if row is None:
            return
        cell = ws.cell(row=row, column=col, value=_cast(value))
        if style_parts:
            _apply_styles(cell, style_parts)

    ALT_FILL = PatternFill(start_color="F2F4F7", end_color="F2F4F7", fill_type="solid")
    HDR_FILL = PatternFill(start_color=NAVY, end_color=NAVY, fill_type="solid")
    HDR_FONT = Font(bold=True, color=WHITE, size=11)
    HDR_ALIGN = Alignment(horizontal="left", vertical="center")

    for sheet_name, lines in _split_sheets(content):
        table_lines_pre, directives_pre, table_row_pre = [], [], None
        for line in lines:
            s = line.strip()
            u = s.upper()
            if s.startswith("|") and s.endswith("|"):
                table_lines_pre.append(line)
            elif any(u.startswith(k) for k in ("CELL:", "STYLE:", "MERGE:", "CHART:",
                                                "CONDITIONAL:", "AUTOFILTER:", "FREEZE:",
                                                "COL_WIDTH:", "COLWIDTH:", "ROW_HEIGHT:",
                                                "ROWHEIGHT:", "TABLE:", "FORMAT:", "VALIDATE:")):
                directives_pre.append(s)
        if not table_lines_pre and not directives_pre:
            # The model wrote headings/bullets ("- **PAN NO**: ABC") instead of a
            # table — keep them as rows rather than saving a blank sheet.
            lines = _text_lines_to_table(lines)
            table_lines_pre = lines
        # Skip sheets with no content
        if not table_lines_pre and not directives_pre:
            continue

        name = sheet_name[:31]
        n = 2
        while name in used_names:
            name = f"{sheet_name[:28]}_{n}"
            n += 1
        used_names.add(name)
        ws = wb.create_sheet(title=name)

        table_lines, directives, table_row = [], [], None

        for line in lines:
            s = line.strip()
            u = s.upper()
            if u.startswith("CELL:"):
                directives.append(("CELL", s[5:].strip()))
            elif u.startswith("STYLE:"):
                directives.append(("STYLE", s[6:].strip()))
            elif u.startswith("MERGE:"):
                directives.append(("MERGE", s[6:].strip()))
            elif u.startswith("CHART:"):
                directives.append(("CHART", s[6:].strip()))
            elif u.startswith("CONDITIONAL:"):
                directives.append(("CONDITIONAL", s[12:].strip()))
            elif u.startswith("AUTOFILTER:"):
                directives.append(("AUTOFILTER", s[11:].strip()))
            elif u.startswith("FREEZE:"):
                directives.append(("FREEZE", s[7:].strip()))
            elif u.startswith("COL_WIDTH:") or u.startswith("COLWIDTH:"):
                directives.append(("COL_WIDTH", s[s.index(":") + 1:].strip()))
            elif u.startswith("ROW_HEIGHT:") or u.startswith("ROWHEIGHT:"):
                directives.append(("ROW_HEIGHT", s[s.index(":") + 1:].strip()))
            elif u.startswith("FORMAT:"):
                directives.append(("FORMAT", s[7:].strip()))
            elif u.startswith("VALIDATE:"):
                directives.append(("VALIDATE", s[9:].strip()))
            elif u.startswith("TABLE:"):
                try:
                    table_row = int(s[6:].strip())
                except ValueError:
                    pass
            elif s.startswith("|") and s.endswith("|"):
                table_lines.append(line)

        rows = _extract_table_rows(table_lines) if table_lines else []
        if rows and target_rows:
            rows = _expand_rows_to_count(rows, target_rows)

        # ── Resolve actual table position ────────────────────────────────────
        last_data_row = 0
        ncols = 0
        _last_col = "A"

        if rows:
            if table_row is None:
                max_cell_row = 0
                for dtype, dval in directives:
                    if dtype == "CELL":
                        parts = [p.strip() for p in dval.split("|")]
                        if parts:
                            r, _ = _parse_ref(parts[0])
                            if r:
                                max_cell_row = max(max_cell_row, r)
                table_row = max_cell_row + 2 if max_cell_row > 0 else 1

            ncols = max(len(r) for r in rows)
            for r in rows:
                while len(r) < ncols:
                    r.append("")
            last_data_row = table_row + len(rows) - 1
            _last_col = get_column_letter(ncols)

            # Write header row
            for j, val in enumerate(rows[0]):
                cell = ws.cell(row=table_row, column=j + 1, value=val)
                cell.fill = HDR_FILL
                cell.font = HDR_FONT
                cell.alignment = HDR_ALIGN

            # Write data rows
            for i, row_data in enumerate(rows[1:], start=table_row + 1):
                for j, val in enumerate(row_data):
                    cell = ws.cell(row=i, column=j + 1, value=_cast(val, row_num=i))
                    if (i - table_row) % 2 == 0:
                        cell.fill = ALT_FILL

            # Auto column widths
            for j in range(ncols):
                w = max(10, min(45, max(len(str(rows[k][j])) for k in range(len(rows))) + 3))
                ws.column_dimensions[get_column_letter(j + 1)].width = w

        # ── Token substitution + range-remap helpers ─────────────────────────
        _hdr_row  = table_row or 1
        _d1_row   = _hdr_row + 1
        _dend_row = last_data_row if last_data_row else _hdr_row

        def _tok(s):
            """Replace {HDR}/{D1}/{DEND}/{DCOL} placeholders with actual row/col."""
            return (s
                .replace("{HDR}",  str(_hdr_row))
                .replace("{D1}",   str(_d1_row))
                .replace("{DEND}", str(_dend_row))
                .replace("{DCOL}", _last_col))

        _RANGE_RE = re.compile(r'^([A-Z]+)(\d+):([A-Z]+)(\d+)$')

        def _fix_range(rng):
            """Fix a cell range so its rows point to the actual table data rows.
            Keeps column letters; shifts the entire row span when rows are above
            the data start (e.g. because the table moved but the AI forgot to update)."""
            rng = _tok(rng).upper().strip()
            m = _RANGE_RE.match(rng)
            if not m or not rows:
                return rng
            c1, r1, c2, r2 = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
            if r1 >= _d1_row:
                # Already in data zone — keep as-is
                return rng
            # r1 is in header/above-header zone: shift the whole span down
            offset = _d1_row - r1
            return f"{c1}{_d1_row}:{c2}{min(r2 + offset, _dend_row)}"

        def _fix_chart_range(rng):
            """Like _fix_range but includes the header row (for series titles)."""
            rng = _tok(rng).upper().strip()
            m = _RANGE_RE.match(rng)
            if not m or not rows:
                return rng
            c1, r1, c2, r2 = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
            # Always use actual table rows (header..last_data_row), keep columns
            return f"{c1}{_hdr_row}:{c2}{_dend_row}"

        # Apply tokens to all remaining directives upfront
        directives = [(dtype, _tok(dval)) for dtype, dval in directives]

        # ── FREEZE and AUTOFILTER: always computed from actual table position ─
        # AI directives for these are intentionally ignored — they are almost
        # always wrong when the table shifts, and correct values are trivial to compute.
        if rows:
            ws.freeze_panes = f"A{_d1_row}"
            ws.auto_filter.ref = f"A{_hdr_row}:{_last_col}{_dend_row}"

        # ── Process all other directives ──────────────────────────────────────
        for dtype, dval in directives:
            parts = [p.strip() for p in dval.split("|")]

            if dtype in ("FREEZE", "AUTOFILTER"):
                pass  # handled above — skip any AI-provided value

            elif dtype == "CELL" and len(parts) >= 2:
                _write(ws, parts[0], parts[1], parts[2:] or None)

            elif dtype == "STYLE" and len(parts) >= 2:
                try:
                    cell_range = _tok(parts[0]).upper()
                    style_parts = parts[1:]
                    for row_cells in ws[cell_range]:
                        cells = row_cells if hasattr(row_cells, "__iter__") else [row_cells]
                        for cell in cells:
                            _apply_styles(cell, style_parts)
                except Exception:
                    pass

            elif dtype == "MERGE":
                try:
                    ws.merge_cells(_tok(dval).strip().upper())
                except Exception:
                    pass

            elif dtype == "COL_WIDTH":
                for spec in re.split(r"[|,]", dval):
                    if ":" in spec:
                        col_l, w = spec.strip().split(":", 1)
                        try:
                            ws.column_dimensions[col_l.strip().upper()].width = float(w.strip())
                        except Exception:
                            pass

            elif dtype == "ROW_HEIGHT":
                for spec in re.split(r"[|,]", dval):
                    if ":" in spec:
                        r_n, h = spec.strip().split(":", 1)
                        try:
                            ws.row_dimensions[int(r_n.strip())].height = float(h.strip())
                        except Exception:
                            pass

            elif dtype == "FORMAT" and len(parts) >= 2:
                cell_range = _fix_range(parts[0])
                fmt = _fmt_str(parts[1])
                try:
                    for row_cells in ws[cell_range]:
                        cells = row_cells if hasattr(row_cells, "__iter__") else [row_cells]
                        for cell in cells:
                            cell.number_format = fmt
                except Exception:
                    pass

            elif dtype == "VALIDATE" and len(parts) >= 2:
                cell_range = _fix_range(parts[0])
                vtype = parts[1].upper().strip()
                try:
                    if vtype == "LIST":
                        options = parts[2].strip() if len(parts) > 2 else ""
                        if re.match(r"^[A-Z]+\d+:[A-Z]+\d+$", options.upper()):
                            formula1 = options
                        else:
                            formula1 = f'"{options}"'
                        dv = DataValidation(type="list", formula1=formula1, allow_blank=True,
                                            showDropDown=False)
                        dv.sqref = cell_range
                        ws.add_data_validation(dv)
                    elif vtype in ("NUMBER", "WHOLE"):
                        min_v = parts[2].strip() if len(parts) > 2 else None
                        max_v = parts[3].strip() if len(parts) > 3 else None
                        kw = dict(type="whole" if vtype == "WHOLE" else "decimal",
                                  allow_blank=True)
                        if min_v and max_v:
                            kw.update(operator="between", formula1=min_v, formula2=max_v)
                        elif min_v:
                            kw.update(operator="greaterThanOrEqual", formula1=min_v)
                        dv = DataValidation(**kw)
                        dv.sqref = cell_range
                        ws.add_data_validation(dv)
                    elif vtype == "DATE":
                        dv = DataValidation(type="date", allow_blank=True)
                        dv.sqref = cell_range
                        ws.add_data_validation(dv)
                except Exception:
                    pass

            elif dtype == "CONDITIONAL" and len(parts) >= 2:
                cell_range = _fix_range(parts[0])
                ctype = parts[1].upper().replace(" ", "")
                try:
                    if ctype == "COLORSCALE":
                        given = [_hex(c) for c in parts[2:5]]
                        c1 = given[0] if len(given) > 0 else "F8696B"
                        c2 = given[1] if len(given) > 1 else "FFEB84"
                        c3 = given[2] if len(given) > 2 else "63BE7B"
                        ws.conditional_formatting.add(cell_range, ColorScaleRule(
                            start_type="min", start_color=c1,
                            mid_type="percentile", mid_value=50, mid_color=c2,
                            end_type="max", end_color=c3,
                        ))
                    elif ctype == "DATABAR":
                        color = _hex(parts[2]) if len(parts) > 2 else "4472C4"
                        ws.conditional_formatting.add(cell_range, DataBarRule(
                            start_type="min", end_type="max", color=color,
                        ))
                    elif ctype in ("GT", "GREATERTHAN"):
                        val = parts[2] if len(parts) > 2 else "0"
                        bg  = _hex(parts[3]) if len(parts) > 3 else "C6EFCE"
                        fg  = _hex(parts[4]) if len(parts) > 4 else "276221"
                        ws.conditional_formatting.add(cell_range, CellIsRule(
                            operator="greaterThan", formula=[val],
                            fill=PatternFill(fill_type="solid", fgColor=bg),
                            font=Font(color=fg, bold=True)))
                    elif ctype in ("LT", "LESSTHAN"):
                        val = parts[2] if len(parts) > 2 else "0"
                        bg  = _hex(parts[3]) if len(parts) > 3 else "FFC7CE"
                        fg  = _hex(parts[4]) if len(parts) > 4 else "9C0006"
                        ws.conditional_formatting.add(cell_range, CellIsRule(
                            operator="lessThan", formula=[val],
                            fill=PatternFill(fill_type="solid", fgColor=bg),
                            font=Font(color=fg, bold=True)))
                    elif ctype in ("GTE", "GREATERTHANEQUAL"):
                        val = parts[2] if len(parts) > 2 else "0"
                        bg  = _hex(parts[3]) if len(parts) > 3 else "C6EFCE"
                        fg  = _hex(parts[4]) if len(parts) > 4 else "276221"
                        ws.conditional_formatting.add(cell_range, CellIsRule(
                            operator="greaterThanOrEqual", formula=[val],
                            fill=PatternFill(fill_type="solid", fgColor=bg),
                            font=Font(color=fg, bold=True)))
                    elif ctype in ("LTE", "LESSTHANEQUAL"):
                        val = parts[2] if len(parts) > 2 else "0"
                        bg  = _hex(parts[3]) if len(parts) > 3 else "FFC7CE"
                        fg  = _hex(parts[4]) if len(parts) > 4 else "9C0006"
                        ws.conditional_formatting.add(cell_range, CellIsRule(
                            operator="lessThanOrEqual", formula=[val],
                            fill=PatternFill(fill_type="solid", fgColor=bg),
                            font=Font(color=fg, bold=True)))
                except Exception:
                    pass

            elif dtype == "CHART" and len(parts) >= 3:
                ctype   = parts[0].lower().strip()
                drange  = _fix_chart_range(parts[1])
                title   = parts[2].strip()
                anchor  = _tok(parts[3]).upper().strip() if len(parts) > 3 else (
                    f"{get_column_letter(ncols + 2)}2" if ncols else "H2")
                try:
                    if ":" not in drange:
                        raise ValueError("invalid range")
                    s_ref, e_ref = drange.split(":", 1)
                    s_row, s_col = _parse_ref(s_ref)
                    e_row, e_col = _parse_ref(e_ref)
                    if s_row is None or e_row is None or s_col is None or e_col is None:
                        raise ValueError("bad ref")

                    if ctype in ("column", "bar", "col"):
                        chart = BarChart(); chart.type = "col"; chart.grouping = "clustered"
                    elif ctype in ("hbar", "horizontal"):
                        chart = BarChart(); chart.type = "bar"; chart.grouping = "clustered"
                    elif ctype == "stacked":
                        chart = BarChart(); chart.type = "col"; chart.grouping = "stacked"
                    elif ctype == "line":
                        chart = LineChart()
                    elif ctype == "pie":
                        chart = PieChart()
                    elif ctype == "area":
                        chart = AreaChart()
                    else:
                        chart = BarChart(); chart.type = "col"; chart.grouping = "clustered"

                    chart.title = title
                    chart.style = 10
                    chart.width = 18
                    chart.height = 12

                    # Add each data column as a separate series so Excel renders them all
                    cat_col = s_col        # first column = categories (e.g. Branch names)
                    data_start_col = s_col + 1
                    data_end_col   = e_col
                    cats = Reference(ws, min_col=cat_col, max_col=cat_col,
                                     min_row=s_row + 1, max_row=e_row)

                    if isinstance(chart, PieChart):
                        # Pie: single series from second column
                        data = Reference(ws, min_col=data_start_col, max_col=data_start_col,
                                         min_row=s_row, max_row=e_row)
                        chart.add_data(data, titles_from_data=True)
                        chart.set_categories(cats)
                    else:
                        # Bar/Line/Area: add each column as its own series
                        for col_i in range(data_start_col, data_end_col + 1):
                            series_data = Reference(ws, min_col=col_i, max_col=col_i,
                                                    min_row=s_row, max_row=e_row)
                            chart.add_data(series_data, titles_from_data=True)
                        chart.set_categories(cats)

                    ws.add_chart(chart, anchor)
                except Exception:
                    pass

    if not wb.sheetnames:
        wb.create_sheet(title="Sheet1")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ── CSV ──────────────────────────────────────────────────────────────────────

def build_csv(content: str, target_rows: int = None) -> bytes:
    """Flatten table content (optionally SHEET-tagged) into a single CSV.

    A CSV can only hold one flat table, so multiple SHEET: sections are
    concatenated with a blank separator row rather than split into files.
    """
    import csv as csv_mod

    all_rows = []
    for _, lines in _split_sheets(content):
        rows = _extract_table_rows(lines)
        if not rows:
            continue
        if target_rows:
            rows = _expand_rows_to_count(rows, target_rows)
        if all_rows:
            all_rows.append([])
        all_rows.extend(rows)

    buf = io.StringIO()
    writer = csv_mod.writer(buf)
    writer.writerows(all_rows)
    return buf.getvalue().encode("utf-8-sig")


# ── TXT ──────────────────────────────────────────────────────────────────────

def build_txt(content: str) -> bytes:
    """Strip markdown styling so a .txt file reads as clean plain text rather
    than showing raw #/**/` markup literally."""
    text = re.sub(r'\*\*(.+?)\*\*', r'\1', content)
    text = re.sub(r'(?<!\*)\*([^*]+?)\*(?!\*)', r'\1', text)
    text = re.sub(r'`(.+?)`', r'\1', text)
    text = re.sub(r'^#{1,6}\s*', '', text, flags=re.MULTILINE)
    return text.encode("utf-8")


# ── DOCX ─────────────────────────────────────────────────────────────────────

def _add_page_number_field(paragraph):
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    for text, kind in ((None, "begin"), ("PAGE", "instr"), (None, "end")):
        run = paragraph.add_run()
        if kind == "instr":
            el = OxmlElement("w:instrText")
            el.set(qn("xml:space"), "preserve")
            el.text = text
            run._r.append(el)
        else:
            fld = OxmlElement("w:fldChar")
            fld.set(qn("w:fldCharType"), kind)
            run._r.append(fld)


def _set_bottom_border(paragraph, color=NAVY, size=8):
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    p = paragraph._p
    pPr = p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(size))
    bottom.set(qn("w:space"), "4")
    bottom.set(qn("w:color"), color)
    pBdr.append(bottom)
    pPr.append(pBdr)


def build_docx(content: str) -> bytes:
    """Convert markdown-like content to a McKinsey-styled Word (.docx) document."""
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    C_NAVY = RGBColor.from_string(NAVY)
    C_INK  = RGBColor.from_string(INK)
    C_GREY = RGBColor.from_string(GREY)

    doc = Document()

    footer = doc.sections[0].footer
    fp = footer.paragraphs[0]
    fp.text = f"{BRAND_LINE}  |  {CONFIDENTIAL}   —   Page "
    for run in fp.runs:
        run.font.color.rgb = C_GREY
        run.font.size = Pt(8.5)
    _add_page_number_field(fp)

    def add_inline(paragraph, text):
        for part in re.split(r'(\*\*.+?\*\*|\*.+?\*|`.+?`)', text):
            if not part:
                continue
            if part.startswith("**") and part.endswith("**"):
                run = paragraph.add_run(part[2:-2]); run.bold = True
            elif part.startswith("*") and part.endswith("*"):
                run = paragraph.add_run(part[1:-1]); run.italic = True
            elif part.startswith("`") and part.endswith("`"):
                run = paragraph.add_run(part[1:-1]); run.font.name = "Consolas"
            else:
                paragraph.add_run(part)

    in_code, code_buf = False, []

    def flush_code():
        nonlocal code_buf
        if code_buf:
            p = doc.add_paragraph()
            run = p.add_run("\n".join(code_buf))
            run.font.name = "Consolas"
            run.font.size = Pt(9.5)
            code_buf = []

    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            if in_code:
                flush_code(); in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue
        if stripped.startswith("### "):
            h = doc.add_heading(level=3); add_inline(h, stripped[4:])
            for run in h.runs:
                run.font.color.rgb = C_INK
        elif stripped.startswith("## "):
            h = doc.add_heading(level=2); add_inline(h, stripped[3:])
            for run in h.runs:
                run.font.color.rgb = C_NAVY
        elif stripped.startswith("# "):
            h = doc.add_heading(level=1); add_inline(h, stripped[2:])
            for run in h.runs:
                run.font.color.rgb = C_NAVY
            _set_bottom_border(h)
        elif stripped.startswith(("- ", "* ", "• ")):
            p = doc.add_paragraph(style="List Bullet")
            add_inline(p, stripped[2:])
        elif re.match(r'^\d+\.\s', stripped):
            p = doc.add_paragraph(style="List Number")
            add_inline(p, re.sub(r'^\d+\.\s', '', stripped))
        elif stripped.startswith("> "):
            p = doc.add_paragraph()
            run = p.add_run(stripped[2:]); run.italic = True; run.font.color.rgb = C_NAVY
        elif stripped in ("---", "***"):
            p = doc.add_paragraph("─" * 40)
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif stripped == "":
            doc.add_paragraph()
        else:
            p = doc.add_paragraph()
            add_inline(p, stripped)

    flush_code()
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ── Dispatch ─────────────────────────────────────────────────────────────────

def render_document(ext: str, content: str, title: str = "Document", style: str = "default", target_rows: int = None) -> bytes:
    ext = ext.lower()
    if ext in (".pptx", ".ppt"):
        return build_pptx(content, style=style)
    if ext == ".pdf":
        return build_pdf(content, title)
    if ext in (".docx", ".doc"):
        return build_docx(content)
    if ext == ".xlsx":
        return build_xlsx(content, target_rows=target_rows)
    if ext == ".csv":
        return build_csv(content, target_rows=target_rows)
    if ext == ".txt":
        return build_txt(content)
    return content.encode("utf-8")


def parse_save_marker(answer: str, fallback_content: str = "", user_text: str = ""):
    """Detect a [SAVE:name] marker in an AI answer and render it.

    user_text: the ORIGINAL user request (not the AI's answer) — checked for
    an explicit row/record count (e.g. "3000+ simulated records") so a
    tabular file (xlsx/csv) can be deterministically expanded to that many
    rows. See _expand_rows_to_count's module comment for why this can't just
    be left to the model to type out.

    Returns (clean_answer, safe_name, ext, content_bytes) if a marker was found
    and rendered, else (answer, None, None, None). Callers own persistence
    (where the bytes get written and how the file is indexed).
    """
    match = SAVE_RE.search(answer)
    if not match:
        # Model attempted a SAVE marker in a form even the lenient regex
        # can't parse. Never leak the raw tag to the user -- strip from
        # that point on and log it so we can see the exact malformed
        # format later.
        loose = re.search(r'\[SAVE\s*:', answer, re.IGNORECASE)
        if loose:
            print(f"[doc_builder] Unparseable SAVE marker, stripped raw tag: {answer[loose.start():loose.start()+200]!r}", flush=True)
            return answer[:loose.start()].strip(), None, None, None
        return answer, None, None, None
    raw_name     = match.group(1).strip()
    file_content = match.group(2).strip()
    if not file_content and fallback_content:
        # Model tagged a save but didn't restate the content (e.g. "make that
        # summary a PDF" about its own previous reply) — reuse that reply.
        file_content = fallback_content.strip()
    clean     = answer[:match.start()].strip()
    if not file_content:
        # nothing to put in the file — an empty workbook/document helps nobody
        print(f"[doc_builder] SAVE marker {raw_name!r} had no content — no file saved", flush=True)
        note = "*(I couldn't create the file because I had no content to put in it — ask again and say what it should contain.)*"
        return (clean + "\n\n" + note).strip(), None, None, None
    safe_name = re.sub(r"[^\w.\-]", "_", raw_name)[:80] or "document.md"
    ext       = os.path.splitext(safe_name)[1].lower() or ".md"
    target_rows = _extract_requested_row_count(user_text) if ext in (".xlsx", ".csv") else None

    style = "default"
    style_match = re.match(r'^\s*STYLE\s*:\s*(\w+)\s*\n(.*)', file_content, re.DOTALL | re.IGNORECASE)
    if style_match:
        style = style_match.group(1).strip().lower()
        file_content = style_match.group(2).strip()

    content_bytes = render_document(ext, file_content, os.path.splitext(safe_name)[0].replace("_", " "), style=style, target_rows=target_rows)
    return clean, safe_name, ext, content_bytes
