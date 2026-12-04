#!/usr/bin/env python3
"""
make_callnumber_strips.py

Generate print-ready PDFs of call-number strips laid out as vertical strips on
Letter portrait pages, optimized to maximize strips per page.

CSV headers (case-insensitive):
    author, short_title, location, call_number

Layout:
    - 4 vertical strips per 8.5 x 11 sheet
    - no borders
    - no margins in PDF
    - trim marks only at top and bottom edges for vertical cuts
    - all text uses one uniform font size across the whole PDF
    - font size auto-shrinks globally until every label fits

Each strip:
    - 10" tall
    - width automatically computed from page width / strips_per_page
    - text grouped at top: location, title block, call number
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from reportlab.graphics.barcode.code128 import Code128
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFError, TTFont as ReportLabTTFont
from reportlab.pdfgen import canvas


# A brand font dropped into this folder (any single .otf/.ttf file) is
# auto-registered and used as the default font — see find_bundled_font().
FONTS_DIR = Path(__file__).parent / "fonts"

_FONT_CACHE: dict = {}  # str(font_path) -> registered ReportLab font name


def find_bundled_font(weight: str = "Regular") -> Optional[Path]:
    """
    Return the font file matching `weight` from FONTS_DIR, if any.

    Matches on whole filename tokens (split on "-"/"_"/space), so a request
    for "Italic" matches "MartinaPlantijn-Italic.otf" but not
    "MartinaPlantijn-BoldItalic.otf" (that's one combined token,
    "bolditalic", not "italic").

    When weight="Regular" and no file is explicitly named that, falls back
    to the first file alphabetically — plain alphabetical order alone would
    otherwise pick "Black" or "Bold" over "Regular" for a family like
    Martina Plantijn. Other weights (e.g. "Italic") return None if no exact
    match exists, so callers can fall back to the base font instead.
    """
    if not FONTS_DIR.is_dir():
        return None
    candidates = sorted(FONTS_DIR.glob("*.otf")) + sorted(FONTS_DIR.glob("*.ttf"))
    if not candidates:
        return None

    target = weight.lower()
    for path in candidates:
        if target in re.split(r"[-_ ]+", path.stem.lower()):
            return path

    return candidates[0] if target == "regular" else None


def resolve_italic_font(font_name: str) -> str:
    """
    Return the font name to use for the italicized portion of the title
    line, given the regular font already resolved for the document.

    ReportLab's built-in fonts have known oblique/italic companions. For a
    custom registered font, look for a sibling "*Italic*" file in FONTS_DIR
    and register that; if none exists, fall back to the regular font name
    (no italic style available) rather than mixing in an unrelated face.
    """
    builtin_italics = {
        "Helvetica": "Helvetica-Oblique",
        "Times-Roman": "Times-Italic",
        "Courier": "Courier-Oblique",
    }
    if font_name in builtin_italics:
        return builtin_italics[font_name]

    italic_path = find_bundled_font("Italic")
    if italic_path is None:
        return font_name

    try:
        return register_font(italic_path)
    except Exception as exc:
        print(
            f"[WARN] Could not register italic font {italic_path.name} "
            f"({exc}); using {font_name} instead.",
            file=sys.stderr,
        )
        return font_name


def _convert_otf_to_ttf(otf_path: Path) -> Path:
    """
    Convert a PostScript/CFF-flavoured .otf to a TrueType-outline .ttf.

    ReportLab's font embedder (reportlab.pdfbase.ttfonts.TTFont) only reads
    the TrueType 'glyf' outline format and raises TTFError("... postscript
    outlines are not supported") on a CFF-flavoured .otf — which is what
    most modern branding/text fonts ship as. This redraws every glyph's
    outline in TrueType form with fontTools + cu2qu (same approach as the
    standalone `otf2ttf` tool) so ReportLab can embed it.

    The converted copy is cached next to the source file and reused as
    long as the source hasn't changed, so repeated PDF generations don't
    re-convert the font every time.
    """
    ttf_path = otf_path.with_suffix(".converted.ttf")
    if ttf_path.exists() and ttf_path.stat().st_mtime >= otf_path.stat().st_mtime:
        return ttf_path

    from cu2qu.pens import Cu2QuPen
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib import TTFont as FontToolsFont, newTable

    font = FontToolsFont(str(otf_path))
    if "CFF " not in font:
        raise ValueError(f"{otf_path.name} has no CFF table to convert.")

    glyph_set = font.getGlyphSet()
    glyph_order = font.getGlyphOrder()
    quad_glyphs = {}
    for name in glyph_order:
        pen = TTGlyphPen(glyph_set)
        glyph_set[name].draw(Cu2QuPen(pen, max_err=1.0, reverse_direction=True))
        quad_glyphs[name] = pen.glyph()

    font["loca"] = newTable("loca")
    font["glyf"] = glyf = newTable("glyf")
    glyf.glyphOrder = glyph_order
    glyf.glyphs = quad_glyphs
    del font["CFF "]
    glyf.compile(font)

    maxp = newTable("maxp")
    maxp.tableVersion = 0x00010000
    maxp.maxZones = 1
    maxp.maxTwilightPoints = 0
    maxp.maxStorage = 0
    maxp.maxFunctionDefs = 0
    maxp.maxInstructionDefs = 0
    maxp.maxStackElements = 0
    maxp.maxSizeOfInstructions = 0
    maxp.maxComponentElements = max(
        (len(getattr(g, "components", []) or []) for g in glyf.glyphs.values()),
        default=0,
    )
    font["maxp"] = maxp
    maxp.compile(font)

    post = font["post"]
    post.formatType = 2.0
    post.extraNames = []
    post.mapping = {}
    post.glyphOrder = glyph_order
    try:
        post.compile(font)
    except OverflowError:
        post.formatType = 3

    font.sfntVersion = "\000\001\000\000"
    font.save(str(ttf_path))
    return ttf_path


def register_font(font_path: Path, font_name: Optional[str] = None) -> str:
    """
    Register a custom .ttf/.otf font file with ReportLab and return the
    name to pass as `font_name` to make_pdf()/draw calls. Transparently
    converts a CFF-flavoured .otf first if ReportLab can't read it directly
    (see _convert_otf_to_ttf).
    """
    font_path = Path(font_path)
    if not font_path.exists():
        raise FileNotFoundError(f"Font file not found: {font_path}")

    name = font_name or font_path.stem
    if _FONT_CACHE.get(str(font_path)) == name:
        return name

    try:
        pdfmetrics.registerFont(ReportLabTTFont(name, str(font_path)))
    except TTFError as exc:
        if "postscript outlines" not in str(exc).lower():
            raise
        try:
            ttf_path = _convert_otf_to_ttf(font_path)
        except ImportError as imp_exc:
            raise RuntimeError(
                f"{font_path.name} is a PostScript/CFF-flavoured .otf, which needs "
                "converting before ReportLab can embed it, but the converter "
                f"couldn't import a required package ({imp_exc}). Run: "
                "pip install fonttools cu2qu"
            ) from imp_exc
        pdfmetrics.registerFont(ReportLabTTFont(name, str(ttf_path)))

    _FONT_CACHE[str(font_path)] = name
    return name


LIBRARY_LABEL = "Carnegie Mellon University Libraries"
LABEL_FONT = "Courier"  # monospace ("monotype") built-in PDF font


def fit_font_size(
    c: canvas.Canvas,
    text: str,
    font_name: str,
    max_width: float,
    start_size: float = 6.0,
    min_size: float = 3.0,
    step: float = 0.25,
) -> float:
    """Return the largest font size (down to min_size) at which text fits max_width."""
    size = start_size
    while size > min_size:
        if c.stringWidth(text, font_name, size) <= max_width:
            return size
        size -= step
    return min_size


def _safe(text: str) -> str:
    """Normalize to ASCII so ReportLab's built-in fonts can render the text.

    Accented Latin characters are decomposed and their base letters kept
    (e.g. é → e, ü → u).  Characters with no ASCII equivalent (e.g. Hebrew,
    CJK) are dropped rather than rendered as black squares.
    """
    normalized = unicodedata.normalize("NFKD", text)
    return normalized.encode("ascii", "ignore").decode("ascii")


@dataclass
class Row:
    author: str
    short_title: str
    location: str
    call_number: str
    volume: str = ""
    copy_number: str = ""
    barcode: str = ""
    contents_title: str = ""
    room: str = ""


def to_printable_ascii(s: str) -> str:
    if not s:
        return ""
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-").replace("…", "...")
    s = s.replace("\u00a0", " ")
    s = unicodedata.normalize("NFKD", s)
    s = s.encode("ascii", "ignore").decode("ascii")
    return " ".join(s.split()).strip()


def read_csv(path: Path) -> List[Row]:
    rows: List[Row] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError("CSV appears to be missing a header row.")

        header_map = {h.strip().lower(): h for h in reader.fieldnames if h is not None}
        required = {"author", "short_title", "location", "call_number"}
        if not required.issubset(header_map.keys()):
            raise ValueError(
                "CSV must have headers: author, short_title, location, call_number"
            )

        has_barcode_col = "barcode" in header_map
        has_volume_col  = "volume" in header_map
        has_copy_col    = "copy_number" in header_map
        has_contents_col = "contents_title" in header_map
        has_room_col    = "room" in header_map

        for i, r in enumerate(reader, start=2):
            author = to_printable_ascii((r.get(header_map["author"]) or "").strip())
            short_title = to_printable_ascii((r.get(header_map["short_title"]) or "").strip())
            location = to_printable_ascii((r.get(header_map["location"]) or "").strip())
            call_number = to_printable_ascii((r.get(header_map["call_number"]) or "").strip())
            volume  = to_printable_ascii((r.get(header_map["volume"]) or "").strip()) if has_volume_col else ""
            copy_number = to_printable_ascii((r.get(header_map["copy_number"]) or "").strip()) if has_copy_col else ""
            barcode = (r.get(header_map["barcode"]) or "").strip() if has_barcode_col else ""
            contents_title = (
                to_printable_ascii((r.get(header_map["contents_title"]) or "").strip())
                if has_contents_col else ""
            )
            room = to_printable_ascii((r.get(header_map["room"]) or "").strip()) if has_room_col else ""

            if not (author or short_title or location or call_number):
                continue
            if not call_number:
                raise ValueError(f"Missing call_number on line {i}")

            rows.append(
                Row(
                    author=author,
                    short_title=short_title,
                    location=location,
                    call_number=call_number,
                    volume=volume,
                    copy_number=copy_number,
                    barcode=barcode,
                    contents_title=contents_title,
                    room=room,
                )
            )
    return rows


def string_width(c: canvas.Canvas, text: str, font_name: str, font_size: float) -> float:
    return c.stringWidth(text, font_name, font_size)


def wrap_text(
    c: canvas.Canvas,
    text: str,
    font_name: str,
    font_size: float,
    max_width_pts: float,
    max_lines: int,
) -> List[str]:
    words = (text or "").replace("\n", " ").strip().split()
    if not words:
        return []

    lines: List[str] = []
    current: List[str] = []

    def width(s: str) -> float:
        return string_width(c, s, font_name, font_size)

    for w in words:
        candidate = " ".join(current + [w]).strip()
        if not current or width(candidate) <= max_width_pts:
            current.append(w)
        else:
            lines.append(" ".join(current))
            current = [w]
            if len(lines) == max_lines - 1:
                break

    if current and len(lines) < max_lines:
        lines.append(" ".join(current))

    used_words = len(" ".join(lines).split())
    if used_words < len(words) and lines:
        ell = " ..."
        last_words = lines[-1].split()
        while last_words:
            candidate = " ".join(last_words) + ell
            if width(candidate) <= max_width_pts:
                lines[-1] = candidate
                break
            last_words.pop()
        else:
            lines[-1] = "..."

    return lines


def draw_trim_marks(
    c: canvas.Canvas,
    page_w: float,
    page_h: float,
    strips_per_page: int,
    mark_len: float = 0.18 * inch,
    mini_rows: int = 1,
) -> None:
    """
    Draw trim marks at the sheet edges marking cut lines between strips.

    For standard layout (mini_rows=1): marks at top/bottom for vertical cuts only.
    For miniature layout (mini_rows=2): also draws marks at left/right for the
    horizontal mid-page cut.
    """
    strip_w = page_w / strips_per_page
    c.saveState()
    c.setLineWidth(0.5)

    # Vertical cut marks (top and bottom edges)
    for i in range(1, strips_per_page):
        x = i * strip_w
        c.line(x, 0, x, mark_len)
        c.line(x, page_h - mark_len, x, page_h)

    # Horizontal cut marks (left and right edges) — miniature only
    if mini_rows > 1:
        strip_h_row = page_h / mini_rows
        for j in range(1, mini_rows):
            y = j * strip_h_row
            c.line(0, y, mark_len, y)
            c.line(page_w - mark_len, y, page_w, y)

    c.restoreState()


def draw_barcode_verso_page(
    c: canvas.Canvas,
    page_rows: List[Optional[Row]],
    strips_per_page: int,
    page_w: float,
    page_h: float,
    strip_w: float,
    strip_h: float,
    y0: float,
    show_trim_marks: bool,
) -> None:
    """
    Draw one verso (back-side) page of barcodes.

    For long-edge double-sided printing, the page is flipped left-to-right,
    so column order is reversed: the barcode for the strip at column 0 on the
    front must appear at the rightmost column on the back, and so on.

    Each barcode is centered both horizontally and vertically within its strip.
    """
    if show_trim_marks:
        draw_trim_marks(c, page_w, page_h, strips_per_page)

    # Short-edge (top-bottom) flip: columns stay in the same left-right order.
    # The page flips vertically, so a barcode placed at the bottom of the PDF
    # strip lands at the top of the physical strip after printing.

    # Fit barcode width inside strip with a small margin on each side
    margin_x = 0.15 * inch
    max_bc_width = strip_w - 2 * margin_x
    bc_height = 0.65 * inch

    # Find a barWidth that keeps the widest barcode within max_bc_width.
    # Code128 encodes digit pairs (Code C), so width ≈ modules × barWidth.
    # Start at 1.4 pt and step down until everything fits.
    bar_width = 1.4
    for _ in range(20):
        fits = True
        for row in page_rows:
            if not row or not row.barcode:
                continue
            probe = Code128(row.barcode, barWidth=bar_width, barHeight=bc_height,
                            humanReadable=False)
            if probe.width > max_bc_width:
                fits = False
                break
        if fits:
            break
        bar_width = round(bar_width - 0.05, 3)
    bar_width = max(bar_width, 0.5)  # never go below 0.5 pt

    label_gap = 3.0  # pts between label and barcode
    label_font_size = fit_font_size(c, LIBRARY_LABEL, LABEL_FONT, max_bc_width)

    for col, row in enumerate(page_rows):
        if not row or not row.barcode:
            continue

        bc = Code128(
            row.barcode,
            barWidth=bar_width,
            barHeight=bc_height,
            humanReadable=True,
            fontSize=7,
        )

        x_strip = col * strip_w
        # Place at the bottom of the PDF strip — after short-edge flip this
        # becomes the top of the physical strip
        bc_y = y0 + (0.198 * inch)

        group_height = bc_height + label_gap + label_font_size
        cx = x_strip + strip_w / 2
        cy = bc_y + group_height / 2

        # Rotate 180° around the group's centre so both the label and the
        # barcode read correctly after the short-edge (top-to-bottom) flip.
        # Drawn in natural (unrotated) order — label above barcode — so that
        # after the flip the label still appears above the barcode.
        c.saveState()
        c.translate(cx, cy)
        c.rotate(180)
        bc.drawOn(c, -bc.width / 2, -group_height / 2)
        c.setFont(LABEL_FONT, label_font_size)
        c.drawCentredString(0, -group_height / 2 + bc_height + label_gap, LIBRARY_LABEL)
        c.restoreState()


def stack_order(rows: List[Row], strips_per_sheet: int) -> List[Optional[Row]]:
    """
    Reorder rows for cut-and-stack collation.

    Strips print in reading order across each sheet, so after the stack of
    sheets is guillotined, each pile holds every Nth item rather than a
    consecutive run. This lays items out down the pages instead: with P
    sheets, item i goes on sheet (i % P) at position (i // P). Pile 1 (the
    leftmost/first position on every sheet) then holds items 1..P in order,
    pile 2 holds P+1..2P, and so on, so stacking pile 1 on pile 2 on pile 3…
    restores the original (call-number) order with no hand sorting.

    Returns a list of length P * strips_per_sheet; unused slots are None and
    always fall at the end of the last pile.
    """
    n = len(rows)
    if n == 0 or strips_per_sheet <= 1:
        return list(rows)
    pages = -(-n // strips_per_sheet)  # ceil
    slots: List[Optional[Row]] = [None] * (pages * strips_per_sheet)
    for i, row in enumerate(rows):
        slots[(i % pages) * strips_per_sheet + (i // pages)] = row
    return slots


def make_pdf(
    rows: List[Row],
    out_path: Path,
    strips_per_page: int = 4,
    show_trim_marks: bool = True,
    strip_height_in: float = 10.0,
    font_name: Optional[str] = None,
    font_size: Optional[float] = None,
    max_middle_lines: int = 8,
    with_barcodes: bool = False,
    miniature: bool = False,
    collate: bool = False,
) -> None:
    if font_name is None:
        bundled = find_bundled_font()
        font_name = "Helvetica"
        if bundled:
            try:
                font_name = register_font(bundled)
            except Exception as exc:
                # A bad/unconvertible font file should never take down PDF
                # generation entirely — fall back to Helvetica and keep going.
                print(
                    f"[WARN] Could not register bundled font {bundled.name} "
                    f"({exc}); falling back to Helvetica.",
                    file=sys.stderr,
                )

    # Short title / contents note render in italic; the author prefix (and
    # the "-" separating it from the rest) stays in the regular weight.
    italic_font_name = resolve_italic_font(font_name)

    page_w, page_h = letter  # 8.5 x 11 portrait
    c = canvas.Canvas(str(out_path), pagesize=(page_w, page_h))

    if miniature:
        # 5 columns × 2 rows = 10 strips per sheet
        _cols = 5
        _rows = 2
        strip_w = page_w / _cols
        strip_h = page_h / _rows
    else:
        _cols = strips_per_page
        _rows = 1
        strip_w = page_w / strips_per_page
        strip_h = strip_height_in * inch

    if strip_h > page_h + 0.01:
        raise ValueError("Strip height exceeds page height.")

    # For standard layout, anchor the strip at the top of the sheet instead of
    # centering it. Centering left ~0.5" of blank paper above the printed
    # content (half of the 1" slack between an 11" sheet and a 10" strip),
    # which read as an oversized top margin on the cut flag. Any leftover
    # slack now falls at the bottom, where it doesn't affect the flag's
    # visible top edge; the only top margin left is pad_top (~0.2").
    # For miniature, strips fill the full page so no offset is needed.
    _std_y0 = max(page_h - strip_h, 0.0)

    # The verso (barcode) page is a separate PDF page that gets physically
    # flipped onto the back of the same sheet (short-edge duplex), which is
    # equivalent to a 180° rotation of the whole page. For the barcode group
    # to land in the same physical strip region as the front-side text —
    # rather than sliding down by whatever offset _std_y0 has — its PDF
    # position has to be mirrored through the page centre:
    # verso_y0 = page_h - _std_y0 - strip_h.
    # When _std_y0 was the centered value this mirrored value equalled
    # itself, which is why one shared offset used to work for both sides.
    _verso_y0 = max(page_h - _std_y0 - strip_h, 0.0)

    # Internal padding / spacing (+ ~10%)
    pad_x = 0.22 * inch
    pad_top = 0.198 * inch
    pad_bottom = 0.198 * inch
    section_gap = 0.154 * inch

    # Font size is fixed rather than auto-shrunk per batch — a batch with a
    # few long titles used to pull the whole page down to a smaller size,
    # so strips from different print runs never matched. Any row whose
    # content doesn't fit at this size just wraps onto more lines (and, as
    # a last resort, truncates with "…") instead of changing the font.
    # Miniature strips are much smaller (5x2 per sheet instead of 4x1), so
    # they default to a smaller fixed size unless one is explicitly given.
    if font_size is None:
        font_size = 8.0 if miniature else 11.0
    global_font_size = font_size

    text_width = strip_w - 2 * pad_x
    line_gap = global_font_size + 1.0
    total_text_area = strip_h - pad_top - pad_bottom

    strips_per_sheet = _cols * _rows

    if collate:
        rows = stack_order(rows, strips_per_sheet)

    idx = 0
    while idx < len(rows):
        if show_trim_marks:
            draw_trim_marks(c, page_w, page_h, _cols, mini_rows=_rows)

        # page_strips: list of (col, y_strip_bottom, row) for this sheet
        page_strips: List[tuple] = []

        for strip_idx in range(strips_per_sheet):
            if idx >= len(rows):
                break

            col = strip_idx % _cols
            visual_row = strip_idx // _cols  # 0 = top, 1 = bottom
            if miniature:
                # visual_row 0 (top) → higher y value in ReportLab coords
                y_start = (_rows - 1 - visual_row) * strip_h
            else:
                y_start = _std_y0

            row = rows[idx]
            idx += 1
            if row is None:
                continue  # empty slot left by stack_order
            page_strips.append((col, y_start, row))

            x = col * strip_w
            y = y_start
            left = x + pad_x

            # Location, with an optional room/drawer note appended, e.g.
            # "POSNER-FLT - RM. 112 (21)". Most rows have no room note (only
            # vault/off-site items get one), so this usually stays a single
            # short line; wrap_text lets it spill to a second line for the
            # rare long ones instead of running off the edge of the strip.
            location_text = row.location or ""
            if row.room:
                location_text = f"{location_text} - {row.room}" if location_text else row.room
            location_text = _safe(location_text).upper()

            # The title line is "Author - Short Title -- Contents Note".
            # Author (and the "-" after it) render in the regular weight;
            # everything from the short title onward renders in italic.
            author_part = _safe(row.author or "")
            rest_text = row.short_title or ""
            if row.contents_title:
                rest_text = f"{rest_text} -- {row.contents_title}" if rest_text else row.contents_title
            rest_text = _safe(rest_text)

            if author_part and rest_text:
                middle = f"{author_part} - {rest_text}"
                regular_word_count = len(author_part.split()) + 1  # + the "-"
            elif author_part:
                middle = author_part
                regular_word_count = len(author_part.split())
            else:
                middle = rest_text
                regular_word_count = 0

            # Call number is split onto one line per whitespace-separated
            # component, matching how LC call numbers are conventionally
            # broken across lines on a spine label — e.g. "DT46 .F8 1809B"
            # becomes "DT46" / ".F8" / "1809B" instead of one long line.
            call_number_lines = _safe(row.call_number or "").split() or [""]

            c.setFont(font_name, global_font_size)

            # Location almost always fits on one line; wrap_text only
            # breaks it onto a second when a room/drawer note makes it long.
            location_lines = wrap_text(
                c, location_text, font_name, global_font_size, text_width, 2
            ) or [""]

            # How much vertical room is left for the wrappable title block
            # depends on this row's own location/call-number line counts
            # and whether a volume/copy line follows, so it's per row.
            trailing_lines = len(call_number_lines)
            if row.volume:
                trailing_lines += 1
            if row.copy_number:
                trailing_lines += 2  # blank line + text, see below
            reserved = (len(location_lines) * line_gap) + section_gap + (trailing_lines * line_gap) + section_gap
            middle_height = total_text_area - reserved
            max_lines_by_height = max(1, int(middle_height // line_gap))
            allowed_middle_lines = max(1, min(max_middle_lines, max_lines_by_height))

            # Compact text block at top of strip
            current_y = y + strip_h - pad_top - global_font_size

            # Location — one line, or two when a room/drawer note is present
            for i, loc_line in enumerate(location_lines):
                if i > 0:
                    current_y -= line_gap
                c.drawString(left, current_y, loc_line)

            # Gap before middle block
            current_y -= (global_font_size + section_gap)

            # Middle block. Wrapping is measured using the regular font —
            # italic glyphs in a matched family are close enough in width
            # that this doesn't meaningfully affect where lines break.
            middle_lines = wrap_text(
                c,
                middle,
                font_name,
                global_font_size,
                text_width,
                allowed_middle_lines,
            )

            word_cursor = 0
            for line in middle_lines:
                cx = left
                for word in line.split():
                    word_font = font_name if word_cursor < regular_word_count else italic_font_name
                    c.setFont(word_font, global_font_size)
                    c.drawString(cx, current_y, word)
                    cx += string_width(c, word + " ", word_font, global_font_size)
                    word_cursor += 1
                current_y -= line_gap
            c.setFont(font_name, global_font_size)

            # Gap before call number
            current_y -= section_gap

            # Call number — one line per component
            for i, cn_line in enumerate(call_number_lines):
                if i > 0:
                    current_y -= line_gap
                c.drawString(left, current_y, cn_line)

            # Volume — only rendered when present
            if row.volume:
                current_y -= line_gap
                c.drawString(left, current_y, _safe(row.volume))

            # Copy number — only rendered when present.
            # Drop an extra blank line above it to set it apart from
            # the call number / volume block.
            if row.copy_number:
                current_y -= 2 * line_gap
                c.drawString(left, current_y, _safe(row.copy_number))

        c.showPage()

        # Verso page: barcodes for short-edge duplex printing
        if with_barcodes and any(r.barcode for _, _, r in page_strips):
            if miniature:
                # Miniature verso: short-edge (top-to-bottom) flip swaps the two rows;
                # columns stay in the same left-right order.
                if show_trim_marks:
                    draw_trim_marks(c, page_w, page_h, _cols, mini_rows=_rows)

                bc_height = 0.35 * inch
                margin_x  = 0.15 * inch
                max_bc_width = strip_w - 2 * margin_x
                bar_width = 1.0
                for _ in range(20):
                    fits = True
                    for _, _, r in page_strips:
                        if not r.barcode:
                            continue
                        probe = Code128(r.barcode, barWidth=bar_width,
                                        barHeight=bc_height, humanReadable=False)
                        if probe.width > max_bc_width:
                            fits = False
                            break
                    if fits:
                        break
                    bar_width = round(bar_width - 0.05, 3)
                bar_width = max(bar_width, 0.5)

                mini_label_gap = 2.0
                mini_label_font_size = fit_font_size(c, LIBRARY_LABEL, LABEL_FONT, max_bc_width)

                for col, strip_y0, row in page_strips:
                    if not row.barcode:
                        continue
                    # Swap rows: top-row strips land in bottom position after flip, vice versa
                    verso_y0 = (_rows - 1) * strip_h - strip_y0
                    bc = Code128(row.barcode, barWidth=bar_width, barHeight=bc_height,
                                 humanReadable=True, fontSize=5)
                    x_strip = col * strip_w
                    bc_y = verso_y0 + 0.198 * inch

                    group_height = bc_height + mini_label_gap + mini_label_font_size
                    cx = x_strip + strip_w / 2
                    cy = bc_y + group_height / 2

                    c.saveState()
                    c.translate(cx, cy)
                    c.rotate(180)
                    bc.drawOn(c, -bc.width / 2, -group_height / 2)
                    c.setFont(LABEL_FONT, mini_label_font_size)
                    c.drawCentredString(0, -group_height / 2 + bc_height + mini_label_gap, LIBRARY_LABEL)
                    c.restoreState()

                c.showPage()
            else:
                # Keep each barcode in its strip's column even when
                # collation leaves some slots on the sheet empty.
                page_rows: List[Optional[Row]] = [None] * _cols
                for col, _, r in page_strips:
                    page_rows[col] = r
                draw_barcode_verso_page(
                    c=c,
                    page_rows=page_rows,
                    strips_per_page=strips_per_page,
                    page_w=page_w,
                    page_h=page_h,
                    strip_w=strip_w,
                    strip_h=strip_h,
                    y0=_verso_y0,
                    show_trim_marks=show_trim_marks,
                )
                c.showPage()

    c.save()
    print(f"Using global font size: {global_font_size} pt")


def main() -> None:
    ap = argparse.ArgumentParser(description="Create vertical call-number strips from a CSV.")
    ap.add_argument("csv", type=Path, help="Input CSV with headers: author,short_title,location,call_number")
    ap.add_argument("-o", "--out", type=Path, default=Path("callnumber_strips.pdf"), help="Output PDF path")
    ap.add_argument("--no-trim-marks", action="store_true", help="Disable trim marks")
    ap.add_argument("--strips-per-page", type=int, default=4, help="Number of strips per page (default: 4)")
    ap.add_argument("--with-barcodes", action="store_true",
                    help="Add a barcode verso page after each strip page (requires 'barcode' column in CSV)")
    ap.add_argument("--collate", action="store_true",
                    help="Order strips for cut-and-stack so piles restack into input order")
    ap.add_argument("--font-size", type=float, default=None,
                    help="Fixed font size in points, same across every strip in every batch (default: 11.0)")
    ap.add_argument("--font-file", type=Path, default=None,
                    help=(
                        "Path to a custom .ttf/.otf font to use instead of Helvetica. "
                        "If omitted, auto-uses whatever single font file is in the "
                        f"'{FONTS_DIR.name}/' folder next to this script, if any."
                    ))
    ap.add_argument("--font-name", type=str, default=None,
                    help="Name to register --font-file under (default: the file's name).")
    args = ap.parse_args()

    rows = read_csv(args.csv)
    if not rows:
        raise SystemExit("No rows found in CSV.")

    font_name = register_font(args.font_file, args.font_name) if args.font_file else None

    make_pdf(
        rows=rows,
        out_path=args.out,
        strips_per_page=args.strips_per_page,
        show_trim_marks=not args.no_trim_marks,
        with_barcodes=args.with_barcodes,
        collate=args.collate,
        font_size=args.font_size,
        font_name=font_name,
    )
    print(f"Wrote: {args.out.resolve()}")


if __name__ == "__main__":
    main()