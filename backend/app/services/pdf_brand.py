"""The Mantiq identity, as the documents draw it: the palette, the mark, the band and the grid.

The colours and the mark are taken from the live site (https://mantiq.solutions and its English page
at /en/), not invented. The palette is the site's own custom properties:

    navy     #16273B   the band, and the ink of the body
    gold     #BDA77E   the mark, the accents and the rules
    gold-hi  #E3D2A8   the light end of the gold strip
    cream    #E8E2D4   warm text on navy, and the tint of the panels
    line     #243553   hairlines and secondary text

Those five are the whole palette these documents draw with. The site's remaining custom properties
(#0E1728 deep, #A9B1C2 muted, #E8745F bad) are not used on a page, so they are not defined here: a
colour that is declared but never drawn is a colour someone will eventually draw by mistake.

The mark is the same geometry the site draws in its header: a gold hexagon with navy nodes on a
connecting path, defined on a 64-unit grid (see `_HEXAGON`, `_PATH`, `_NODES`). It is drawn as vector
paths, so it stays sharp at any size and needs no image file.

The site declares no webfont: its stack is the system UI face with Noto Sans Arabic as the Arabic
fallback. The documents keep the Noto Naskh Arabic face the package already ships and shapes through
HarfBuzz (`services.pdf_fonts`), and Latin stays on Helvetica.
"""
from __future__ import annotations

from reportlab.lib.colors import Color, HexColor
from reportlab.lib.units import mm

# ---------------------------------------------------------------- the palette (from the site)
NAVY = HexColor("#16273B")
LINE = HexColor("#243553")
GOLD = HexColor("#BDA77E")
GOLD_HI = HexColor("#E3D2A8")
CREAM = HexColor("#E8E2D4")

# ---------------------------------------------------------------- the grid
MARGIN = 18 * mm          # the page's side margin, both directions
BAND = 47 * mm            # the navy header band
STRIP = 1.6 * mm          # the gold gradient strip along the band's bottom edge
GUTTER = 6 * mm           # the gap between the panels in the summary row
BASELINE = 4.4 * mm       # the vertical rhythm of the body

# ---------------------------------------------------------------- the mark, on its 64-unit grid
_HEXAGON = ((59, 32), (45.5, 55.4), (18.5, 55.4), (5, 32), (18.5, 8.6), (45.5, 8.6))
_PATH = (((13, 32), (51, 32)), ((27, 32), (27, 19)), ((38, 32), (38, 45)))
_NODES = ((13, 32), (51, 32), (27, 19), (38, 45))


def _mix(start: HexColor, end: HexColor, t: float) -> Color:
    return Color(start.red + (end.red - start.red) * t,
                 start.green + (end.green - start.green) * t,
                 start.blue + (end.blue - start.blue) * t)


def mark(pdf, x: float, y: float, size: float, *, gold=GOLD, ink=NAVY) -> None:
    """The Mantiq mark: the site's hexagon-with-nodes, drawn from its own coordinates.

    `x`, `y` are the bottom-left corner of a `size` square. The viewBox is 64 units with y running
    down, so a point (px, py) lands at (x + px*size/64, y + (64 - py)*size/64).
    """
    unit = size / 64.0

    def point(px: float, py: float) -> tuple[float, float]:
        return x + px * unit, y + (64.0 - py) * unit

    pdf.saveState()
    # The hexagon is filled *and* stroked in the same gold with round joins: that is what gives the
    # site's mark its soft corners at 5/64 of the box.
    path = pdf.beginPath()
    for index, (px, py) in enumerate(_HEXAGON):
        cx, cy = point(px, py)
        if index == 0:
            path.moveTo(cx, cy)
        else:
            path.lineTo(cx, cy)
    path.close()
    pdf.setFillColor(gold)
    pdf.setStrokeColor(gold)
    pdf.setLineWidth(5 * unit)
    pdf.setLineJoin(1)
    pdf.setLineCap(1)
    pdf.drawPath(path, stroke=1, fill=1)

    # The connecting path, in ink.
    pdf.setStrokeColor(ink)
    pdf.setLineWidth(2.8 * unit)
    for (ax, ay), (bx, by) in _PATH:
        x1, y1 = point(ax, ay)
        x2, y2 = point(bx, by)
        pdf.line(x1, y1, x2, y2)

    # The nodes: an ink ring with a gold centre, exactly as the site draws them.
    for px, py in _NODES:
        cx, cy = point(px, py)
        pdf.setFillColor(ink)
        pdf.circle(cx, cy, 4.8 * unit, stroke=0, fill=1)
        pdf.setFillColor(gold)
        pdf.circle(cx, cy, 2.0 * unit, stroke=0, fill=1)
    pdf.restoreState()


def hexagon(pdf, cx: float, cy: float, half_width: float, *, color=GOLD, width: float = 0.7,
            alpha: float = 1.0, filled: bool = False) -> None:
    """A bare hexagon on the same proportions as the mark, for the band's background motif."""
    half_height = half_width * (23.4 / 27.0)
    points = ((cx + half_width, cy), (cx + half_width / 2, cy + half_height),
              (cx - half_width / 2, cy + half_height), (cx - half_width, cy),
              (cx - half_width / 2, cy - half_height), (cx + half_width / 2, cy - half_height))
    pdf.saveState()
    path = pdf.beginPath()
    for index, (px, py) in enumerate(points):
        if index == 0:
            path.moveTo(px, py)
        else:
            path.lineTo(px, py)
    path.close()
    pdf.setStrokeColor(color)
    pdf.setLineWidth(width)
    pdf.setLineJoin(1)
    pdf.setStrokeAlpha(alpha)
    if filled:
        pdf.setFillColor(color)
        pdf.setFillAlpha(alpha)
        pdf.drawPath(path, stroke=0, fill=1)
    else:
        pdf.drawPath(path, stroke=1, fill=0)
    pdf.restoreState()


# ---------------------------------------------------------------- text
def runs_of(text: str, size: float, *, bold: bool = False):
    from app.services.pdf_fonts import layout

    return layout(text, size, bold=bold)


def measure(text: str, size: float, *, bold: bool = False) -> float:
    return sum(width for _, _, width in runs_of(text, size, bold=bold))


def fit(text: str, size: float, max_width: float, *, bold: bool = False) -> str:
    """Trim a line to its column, measuring the shaped runs (Arabic widths differ from raw ones)."""
    if max_width <= 0 or measure(text, size, bold=bold) <= max_width:
        return text
    trimmed = text
    while trimmed and measure(f"{trimmed}...", size, bold=bold) > max_width:
        trimmed = trimmed[:-1]
    return f"{trimmed}..." if trimmed else ""


def wrap(text: str, size: float, max_width: float, *, bold: bool = False,
         max_lines: int = 3) -> list[str]:
    """Greedy word wrap measured through the shaper, so an Arabic line breaks where it fits."""
    words = (text or "").split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and measure(candidate, size, bold=bold) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = fit(lines[-1], size, max_width, bold=bold)
    return lines


def text(pdf, value: str, y: float, size: float, *, x: float, align: str = "left",
         bold: bool = False, color=NAVY, letter_spacing: float = 0.0,
         max_width: float | None = None, alpha: float = 1.0) -> float:
    """Draw one mixed-script line and return the width it took.

    `align` is a page direction: 'left' puts the line's left edge at `x`, 'right' its right edge,
    'center' centres it on `x`. Each script run is drawn in its own face, in visual order.
    """
    from app.services.pdf_fonts import has_arabic, shaped

    if not value:
        return 0.0
    value = fit(value, size, max_width, bold=bold) if max_width is not None else value
    runs = runs_of(value, size, bold=bold)
    tracking = [(run, has_arabic(run) is False) for run, _, _ in runs]
    extra = sum(letter_spacing * len(run) for run, latin in tracking if latin and letter_spacing)
    total = sum(width for _, _, width in runs) + extra
    if align == "right":
        cursor = x - total
    elif align == "center":
        cursor = x - total / 2.0
    else:
        cursor = x
    pdf.saveState()
    pdf.setFillColor(color)
    if alpha != 1.0:
        pdf.setFillAlpha(alpha)
    # `tracking` is built from `runs` one row per run, so the two are always the same length;
    # strict=True turns a future divergence into a crash instead of silently dropping runs.
    for (run, font, width), (_, latin) in zip(runs, tracking, strict=True):
        pdf.setFont(font, size)
        if letter_spacing and latin:
            # Tracking is a Latin device: an Arabic run is shaped as one buffer and must not be
            # pulled apart. A Latin run needs no shaper, so it can carry the extra advance.
            block = pdf.beginText(cursor, y)
            block.setFont(font, size)
            block.setCharSpace(letter_spacing)
            block.textOut(run)
            pdf.drawText(block)
            cursor += width + letter_spacing * len(run)
        else:
            pdf.drawString(cursor, y, shaped(run, font, size))
            cursor += width
    pdf.restoreState()
    return total


def hairline(pdf, x1: float, y: float, x2: float, *, color=LINE, width: float = 0.5,
             alpha: float = 1.0) -> None:
    pdf.saveState()
    pdf.setStrokeColor(color)
    pdf.setLineWidth(width)
    pdf.setStrokeAlpha(alpha)
    pdf.line(x1, y, x2, y)
    pdf.restoreState()


def panel(pdf, x: float, y: float, width: float, height: float, *, fill=NAVY,
          radius: float = 1.5 * mm, alpha: float = 1.0) -> None:
    pdf.saveState()
    pdf.setFillColor(fill)
    if alpha != 1.0:
        pdf.setFillAlpha(alpha)
    pdf.roundRect(x, y, width, height, radius, stroke=0, fill=1)
    pdf.restoreState()


def accent_bar(pdf, x: float, y: float, width: float, height: float, *, rtl: bool,
               color=GOLD, thickness: float = 1.2 * mm) -> None:
    """The gold edge that marks the reading start of a panel."""
    pdf.saveState()
    pdf.setFillColor(color)
    if rtl:
        pdf.rect(x + width - thickness, y, thickness, height, stroke=0, fill=1)
    else:
        pdf.rect(x, y, thickness, height, stroke=0, fill=1)
    pdf.restoreState()


# ---------------------------------------------------------------- the header band
def _gradient_strip(pdf, page_w: float, y: float, *, height: float = STRIP, slices: int = 40) -> None:
    """The site's gold gradient (#E3D2A8 to #BDA77E), as a strip along the band's bottom edge."""
    step = page_w / slices
    pdf.saveState()
    for index in range(slices):
        pdf.setFillColor(_mix(GOLD_HI, GOLD, index / (slices - 1)))
        pdf.rect(index * step, y, step + 0.6, height, stroke=0, fill=1)
    pdf.restoreState()


def _motif(pdf, page_w: float, top: float, *, band: float = BAND) -> None:
    """The site's hexagon-and-nodes idea, kept at the edge of visibility inside the band.

    The motif is clipped to the band: a hexagon that bleeds onto the white body reads as a printing
    fault, not as a watermark.
    """
    cx = page_w * 0.5
    cy = top - band * 0.5
    pdf.saveState()
    clip = pdf.beginPath()
    clip.rect(0, top - band, page_w, band)
    pdf.clipPath(clip, stroke=0, fill=0)
    hexagon(pdf, cx, cy, 44 * mm, width=0.6, alpha=0.11)
    hexagon(pdf, cx, cy, 28 * mm, width=0.4, alpha=0.06)
    half_height = 44 * mm * (23.4 / 27.0)
    for px, py in ((cx + 44 * mm, cy), (cx - 22 * mm, cy + half_height / 2),
                   (cx + 22 * mm, cy - half_height / 2)):
        pdf.setFillColor(GOLD)
        pdf.setFillAlpha(0.20)
        pdf.circle(px, py, 1.0 * mm, stroke=0, fill=1)
    pdf.restoreState()


def band(pdf, page_w: float, page_h: float, *, brand: str, title: str, code: str, rtl: bool,
         chip: str | None = None) -> float:
    """Draw the header band and return the y where the body starts."""
    top = page_h
    pdf.saveState()
    pdf.setFillColor(NAVY)
    pdf.rect(0, top - BAND, page_w, BAND, stroke=0, fill=1)
    pdf.restoreState()
    _motif(pdf, page_w, top)
    _gradient_strip(pdf, page_w, top - BAND)

    # The mark and the brand line sit at the reading start; the title, the number and the status chip
    # at the reading end. The same asymmetry as the site's own header.
    size = 13 * mm
    mark_x = (page_w - MARGIN - size) if rtl else MARGIN
    mark_y = top - 8 * mm - size
    mark(pdf, mark_x, mark_y, size)

    brand_baseline = mark_y + size / 2 - 1.55 * mm
    if rtl:
        text(pdf, brand, brand_baseline, 9, x=mark_x - 4 * mm, align="right", bold=True,
             color=CREAM, letter_spacing=0.3)
    else:
        text(pdf, brand, brand_baseline, 9, x=mark_x + size + 4 * mm, align="left", bold=True,
             color=CREAM, letter_spacing=0.3)

    end_x = MARGIN if rtl else page_w - MARGIN
    end_align = "left" if rtl else "right"
    text(pdf, title, top - 20 * mm, 24, x=end_x, align=end_align, bold=True, color=GOLD)
    text(pdf, code, top - 28 * mm, 10.5, x=end_x, align=end_align, color=CREAM,
         letter_spacing=0.7, alpha=0.92)

    if chip:
        chip_size = 8
        chip_width = measure(chip, chip_size, bold=True) + 8 * mm
        chip_height = 6.4 * mm
        chip_y = top - 38.4 * mm
        chip_x = end_x if rtl else end_x - chip_width
        pdf.saveState()
        pdf.setStrokeColor(GOLD)
        pdf.setLineWidth(0.7)
        pdf.setStrokeAlpha(0.85)
        pdf.roundRect(chip_x, chip_y, chip_width, chip_height, chip_height / 2, stroke=1, fill=0)
        pdf.restoreState()
        text(pdf, chip, chip_y + 2.1 * mm, chip_size, x=chip_x + chip_width / 2, align="center",
             bold=True, color=GOLD_HI, letter_spacing=0.4)

    return top - BAND - 9 * mm


def continuation(pdf, page_w: float, page_h: float, *, brand: str, code: str, rtl: bool) -> float:
    """A quiet header for the pages after the first: the mark, the brand and the number, no band."""
    size = 8 * mm
    mark_x = (page_w - MARGIN - size) if rtl else MARGIN
    mark_y = page_h - 12 * mm
    mark(pdf, mark_x, mark_y, size)
    baseline = mark_y + size / 2 - 1.5 * mm
    if rtl:
        text(pdf, brand, baseline, 7.5, x=mark_x - 3 * mm, align="right", color=LINE)
        text(pdf, code, baseline, 7.5, x=MARGIN, align="left", color=LINE)
    else:
        text(pdf, brand, baseline, 7.5, x=mark_x + size + 3 * mm, align="left", color=LINE)
        text(pdf, code, baseline, 7.5, x=page_w - MARGIN, align="right", color=LINE)
    hairline(pdf, MARGIN, page_h - 16 * mm, page_w - MARGIN, color=GOLD, width=0.6, alpha=0.55)
    return page_h - 24 * mm


def footer(pdf, page_w: float, *, brand: str, note: str, rtl: bool) -> None:
    """The closing line: the mark and the brand at the reading start, the note at the end."""
    baseline = 11 * mm
    hairline(pdf, MARGIN, 17 * mm, page_w - MARGIN, color=GOLD, width=0.6, alpha=0.55)
    size = 4.6 * mm
    mark_x = (page_w - MARGIN - size) if rtl else MARGIN
    mark(pdf, mark_x, baseline - 1.2 * mm, size)
    if rtl:
        text(pdf, brand, baseline, 6.8, x=mark_x - 2.4 * mm, align="right", color=LINE,
             max_width=70 * mm)
    else:
        text(pdf, brand, baseline, 6.8, x=mark_x + size + 2.4 * mm, align="left", color=LINE,
             max_width=70 * mm)
    if note:
        if rtl:
            text(pdf, note, baseline, 6.5, x=MARGIN, align="left", color=LINE, alpha=0.85,
                 max_width=page_w - 2 * MARGIN - 80 * mm)
        else:
            text(pdf, note, baseline, 6.5, x=page_w - MARGIN, align="right", color=LINE,
                 alpha=0.85, max_width=page_w - 2 * MARGIN - 80 * mm)


# ---------------------------------------------------------------- the table
HEADER_H = 9.4 * mm
ROW_H = 8.8 * mm
LINE_H = 4.4 * mm
CELL_PAD = 2.5 * mm


def table(pdf, *, y: float, columns: list[str], rows: list[list[str]],
          edges: list[tuple[float, float]], aligns: list[str], rtl: bool,
          page_break=None) -> float:
    """The lines table: a navy header, zebra rows and end-anchored money columns.

    `edges` gives each column its (left, right) in page coordinates, already ordered for the reading
    direction, and `aligns` says which edge each column is flush to. A cell wraps inside its own
    column instead of running into its neighbour, so a long amount is printed whole on two lines
    rather than cut to "1,250,000.00 E...".
    """
    def cell_width(index: int) -> float:
        left_x, right_x = edges[index]
        return right_x - left_x - 2 * CELL_PAD

    def draw_header(at: float) -> float:
        x0 = min(edge[0] for edge in edges)
        x1 = max(edge[1] for edge in edges)
        pdf.saveState()
        pdf.setFillColor(NAVY)
        pdf.rect(x0, at - HEADER_H, x1 - x0, HEADER_H, stroke=0, fill=1)
        pdf.restoreState()
        baseline = at - HEADER_H + 3.4 * mm
        for index, name in enumerate(columns):
            left_x, right_x = edges[index]
            if aligns[index] == "right":
                text(pdf, name, baseline, 7, x=right_x - CELL_PAD, align="right", bold=True,
                     color=CREAM, letter_spacing=0.5, max_width=cell_width(index))
            else:
                text(pdf, name, baseline, 7, x=left_x + CELL_PAD, align="left", bold=True,
                     color=CREAM, letter_spacing=0.5, max_width=cell_width(index))
        # the gold edge under the header: the same accent the band closes with
        pdf.saveState()
        pdf.setFillColor(GOLD)
        pdf.rect(x0, at - HEADER_H - 0.6 * mm, x1 - x0, 0.6 * mm, stroke=0, fill=1)
        pdf.restoreState()
        return at - HEADER_H - 0.6 * mm

    y = draw_header(y)
    x0 = min(edge[0] for edge in edges)
    x1 = max(edge[1] for edge in edges)
    for index, row in enumerate(rows):
        wrapped = [wrap(str(cell), 8.5, cell_width(column), max_lines=2) or [""]
                   for column, cell in enumerate(row)]
        height = max(ROW_H, max(len(lines) for lines in wrapped) * LINE_H + 4.0 * mm)
        if y - height < 26 * mm:
            # close the table before turning the page: a table that runs off the edge with no rule
            # under it reads as a printing fault
            hairline(pdf, x0, y, x1, color=GOLD, width=0.8, alpha=0.75)
            pdf.showPage()
            y = page_break() if page_break is not None else y
            y = draw_header(y)
        if index % 2 == 1:
            pdf.saveState()
            pdf.setFillColor(GOLD)
            pdf.setFillAlpha(0.07)
            pdf.rect(x0, y - height, x1 - x0, height, stroke=0, fill=1)
            pdf.restoreState()
        for column, lines in enumerate(wrapped):
            left_x, right_x = edges[column]
            top = y - (height - len(lines) * LINE_H) / 2
            baseline = top - 3.2 * mm
            for line in lines:
                if aligns[column] == "right":
                    text(pdf, line, baseline, 8.5, x=right_x - CELL_PAD, align="right", color=NAVY)
                else:
                    text(pdf, line, baseline, 8.5, x=left_x + CELL_PAD, align="left", color=NAVY)
                baseline -= LINE_H
        y -= height
        if index < len(rows) - 1:
            hairline(pdf, x0, y, x1, color=LINE, width=0.4, alpha=0.12)
    hairline(pdf, x0, y, x1, color=GOLD, width=0.8, alpha=0.75)
    return y


# ---------------------------------------------------------------- the blocks that frame the table
def party_block(pdf, x: float, y: float, width: float, *, label: str, value: str,
                rtl: bool, detail: str | None = None) -> float:
    """Who the document is with: a small tracked label over the name, at the reading start."""
    align = "right" if rtl else "left"
    anchor = x + width if rtl else x
    text(pdf, label, y, 6.8, x=anchor, align=align, color=LINE, letter_spacing=1.0)
    y -= 6.4 * mm
    for line in wrap(value, 12.5, width, bold=True, max_lines=2):
        text(pdf, line, y, 12.5, x=anchor, align=align, bold=True, color=NAVY)
        y -= 5.6 * mm
    if detail:
        for line in wrap(detail, 8.5, width, max_lines=2):
            text(pdf, line, y - 0.6 * mm, 8.5, x=anchor, align=align, color=LINE)
            y -= 4.4 * mm
    return y


def facts_block(pdf, x: float, y: float, width: float, items: list[tuple[str, str]], *,
                rtl: bool, row_h: float = 8.4 * mm) -> float:
    """The document's own facts as a quiet panel: label at the start, value at the end of each row.

    A value that does not fit its half wraps onto a second line and the row grows, because a fact cut
    to "DAP - 6..." is a fact the reader has to ask about.
    """
    if not items:
        return y
    inner = width - 11 * mm
    value_width = inner * 0.56
    rows: list[tuple[str, list[str], float]] = []
    for label_text, value_text in items:
        lines = wrap(value_text, 8.8, value_width, bold=True, max_lines=2) or [""]
        rows.append((label_text, lines, max(row_h, len(lines) * LINE_H + 4.2 * mm)))
    height = sum(row[2] for row in rows) + 3.6 * mm
    panel(pdf, x, y - height, width, height, fill=CREAM, alpha=0.5, radius=1.2 * mm)
    accent_bar(pdf, x, y - height, width, height, rtl=rtl)
    top = y - 1.8 * mm
    for index, (label_text, lines, height_of_row) in enumerate(rows):
        baseline = top - 5.4 * mm
        start_x = (x + width - 5.5 * mm) if rtl else (x + 5.5 * mm)
        end_x = (x + 5.5 * mm) if rtl else (x + width - 5.5 * mm)
        text(pdf, label_text, baseline, 7.2, x=start_x, align="right" if rtl else "left",
             color=LINE, letter_spacing=0.4, max_width=inner * 0.40)
        for line in lines:
            text(pdf, line, baseline, 8.8, x=end_x, align="left" if rtl else "right",
                 bold=True, color=NAVY, max_width=value_width)
            baseline -= LINE_H
        top -= height_of_row
        if index < len(rows) - 1:
            hairline(pdf, x + 5.5 * mm, top + 1.1 * mm, x + width - 5.5 * mm,
                     color=LINE, width=0.4, alpha=0.15)
    return y - height


def total_panel(pdf, x: float, y: float, width: float, *, label: str, amount: str,
                rtl: bool, height: float = 23 * mm) -> float:
    """The total, in the one place the eye goes first: navy field, cream label, gold figure."""
    panel(pdf, x, y - height, width, height, fill=NAVY, radius=1.6 * mm)
    accent_bar(pdf, x, y - height, width, height, rtl=rtl, color=GOLD)
    inset = 7 * mm
    start_x = (x + width - inset) if rtl else (x + inset)
    text(pdf, label, y - 7.6 * mm, 7.2, x=start_x, align="right" if rtl else "left",
         color=CREAM, letter_spacing=0.8, alpha=0.85)
    text(pdf, amount, y - 17.4 * mm, 19, x=start_x, align="right" if rtl else "left",
         bold=True, color=GOLD_HI, max_width=width - 2 * inset)
    return y - height


def note_panel(pdf, x: float, y: float, width: float, notes: list[str], *, rtl: bool,
               min_height: float = 0) -> float:
    """The small print: the document's own note, in the quiet panel beside the total."""
    lines: list[str] = []
    for note in notes:
        lines.extend(wrap(note, 7.6, width - 12 * mm, max_lines=3))
    height = max(len(lines) * 4.4 * mm + 8 * mm, min_height)
    panel(pdf, x, y - height, width, height, fill=CREAM, alpha=0.5, radius=1.2 * mm)
    accent_bar(pdf, x, y - height, width, height, rtl=rtl)
    inset = 6 * mm
    start_x = (x + width - inset) if rtl else (x + inset)
    # centred in the panel, so a one-line note does not hang off the top edge of a tall block
    baseline = y - (height - len(lines) * 4.4 * mm) / 2 - 3.2 * mm
    for line in lines:
        text(pdf, line, baseline, 7.6, x=start_x, align="right" if rtl else "left",
             color=LINE, max_width=width - 2 * inset)
        baseline -= 4.4 * mm
    return y - height
