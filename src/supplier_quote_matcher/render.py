"""Render each generated quote to PDF twice: row by row and column by column.

Decision 009: one visual template, two drawing orders. The pages are
pixel-identical, the text layers are not. Drawing order is a hidden property of
real PDFs, and extraction (milestone 3) has to survive it.

The renderer never computes, rounds or reformats a value. It prints the strings
stored in the quote record, after one documented filter, `printable()`.

Run:  uv run python -m supplier_quote_matcher.render
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from supplier_quote_matcher.generate import PROJECT_ROOT, Quote

FONT_NAME = "DejaVuSans"
FONT_FILE = Path(__file__).parent / "fonts" / "DejaVuSans.ttf"

ORDERS = ("rows", "columns")

# Fixed, clearly fictional placeholders for header fields the record lacks.
PLACEHOLDER_ADDRESS = "1 rue de l'Exemple, 00000 Villefictive"
PLACEHOLDER_SIRET = "000 000 000 00000"
PLACEHOLDER_CLIENT = "Client fictif SARL"

# Page geometry, in points (1 pt = 1/72 inch). PDF's y axis points UP.
PAGE_W, PAGE_H = A4
MARGIN_X = 40
BOTTOM_MARGIN = 60
SIZE = 9  # table font size
LEADING = 11  # distance between wrapped fragments
ROW_GAP = 6  # extra space between table rows
TABLE_TOP = 700

# (header label, x, alignment). For "right", x is the right edge.
# Gaps between columns are >= 20 pt for the widest value in the data, so that
# layout-mode extraction separates columns with 2+ spaces.
COLUMNS = [
    ("N°", 62, "right"),
    ("Réf.", 82, "left"),
    ("Désignation", 180, "left"),
    ("Qté", 378, "right"),
    ("Unité", 400, "left"),
    ("PU HT", 480, "right"),
    ("Montant HT", PAGE_W - MARGIN_X, "right"),
]
DESIGNATION_COL = 2
DESIGNATION_WIDTH = 160


class PageOverflowError(Exception):
    """The quote does not fit on one page. Raised instead of cutting it."""


def drop_astral(text: str) -> str:
    """Rule 1 of printable(): remove characters above U+FFFF.

    ReportLab 5.1.3 writes them (emoji) to the text layer in a form pypdf can't
    read, and doesn't shape flags.
    """
    return "".join(c for c in text if ord(c) <= 0xFFFF)


def collapse_whitespace(text: str) -> str:
    """Rule 2 of printable(): every run of whitespace becomes one space; leading
    and trailing whitespace is stripped.

    A printed page can't show the difference between one space and two, and
    layout-mode extraction reads a wide gap as a column break.
    """
    return " ".join(text.split())


def printable(text: str) -> str:
    """The text as it can appear on the page and come back out of it.

    The one shared definition, used by the renderer and by every check that
    compares text against a PDF (criterion 4 here, milestone 3's comparisons
    later). Rule 1 runs first, so removing an emoji between two spaces can't
    leave a double space behind. Nothing else is changed. See decision 009.
    """
    return collapse_whitespace(drop_astral(text))


def _font() -> TTFont:
    try:
        return pdfmetrics.getFont(FONT_NAME)
    except KeyError:
        font = TTFont(FONT_NAME, str(FONT_FILE))
        pdfmetrics.registerFont(font)
        return font


def _drawable(text: str, quote_id: str) -> str:
    """printable(text), after checking the font has a glyph for every character.

    A missing glyph would draw an empty box while the text layer still holds
    the character: a broken page that passes every text check. So it raises.
    """
    out = printable(text)
    glyphs = _font().face.charToGlyph
    missing = sorted({c for c in out if ord(c) not in glyphs})
    if missing:
        raise ValueError(
            f"{quote_id}: font {FONT_NAME} has no glyph for "
            + ", ".join(f"{c!r} (U+{ord(c):04X})" for c in missing)
        )
    return out


def _width(text: str, size: float = SIZE) -> float:
    return pdfmetrics.stringWidth(text, FONT_NAME, size)


def wrap(text: str, width: float = DESIGNATION_WIDTH) -> list[str]:
    """Split text into fragments no wider than `width`, breaking only at spaces.

    Joining the fragments with single spaces gives back `text` exactly; nothing
    is truncated. A word wider than the column raises instead of being cut.
    """
    words = text.split(" ")
    for w in words:
        if _width(w) > width:
            raise ValueError(f"word wider than the column ({width} pt): {w!r}")
    fragments: list[str] = []
    current = words[0]
    for w in words[1:]:
        candidate = f"{current} {w}"
        if _width(candidate) <= width:
            current = candidate
        else:
            fragments.append(current)
            current = w
    fragments.append(current)
    assert " ".join(fragments) == text, "wrap lost text"
    return fragments


@dataclass(frozen=True)
class Cell:
    row: int  # 0 = table header
    col: int
    frag: int  # fragment index within the cell (wrapped designations)
    x: float
    y: float
    align: str
    text: str


@dataclass
class Layout:
    quote: Quote
    header: list[tuple[float, float, str, float, str]]  # (x, y, text, size, align)
    cells: list[Cell]
    footer: list[tuple[float, float, str, float, str]]
    rules: list[float]  # y of each horizontal rule
    fragments: dict[int, list[str]]  # line_no -> designation fragments


def layout(quote: Quote) -> Layout:
    """Place every string on the page. Pure geometry; no drawing yet."""
    qid = quote.quote_id

    def t(s: str) -> str:
        return _drawable(s, qid)

    right = PAGE_W - MARGIN_X
    header = [
        (MARGIN_X, 800, "DEVIS", 18, "left"),
        (right, 802, t(f"N° de devis : {quote.quote_id}"), 10, "right"),
        (right, 788, t(f"Date : {quote.issue_date}"), 10, "right"),
        (MARGIN_X, 765, t(quote.supplier), 11, "left"),
        (MARGIN_X, 751, t(PLACEHOLDER_ADDRESS), 9, "left"),
        (MARGIN_X, 739, t(f"SIRET : {PLACEHOLDER_SIRET}"), 9, "left"),
        (330, 765, t("Client :"), 9, "left"),
        (330, 751, t(PLACEHOLDER_CLIENT), 11, "left"),
    ]

    cells: list[Cell] = []
    for c, (label, x, align) in enumerate(COLUMNS):
        cells.append(Cell(0, c, 0, x, TABLE_TOP, align, t(label)))
    rules = [TABLE_TOP - 5]

    fragments: dict[int, list[str]] = {}
    y = TABLE_TOP - LEADING - ROW_GAP
    for ql in quote.lines:
        r = ql.rendered
        frags = wrap(t(r.designation))
        fragments[ql.line_no] = frags
        values = [
            str(ql.line_no),
            t(r.ref),
            None,  # designation, placed fragment by fragment below
            str(r.quantity),
            t(r.unit),
            str(r.unit_price),
            str(r.line_total),
        ]
        for c, value in enumerate(values):
            _, x, align = COLUMNS[c]
            if c == DESIGNATION_COL:
                for k, frag in enumerate(frags):
                    cells.append(
                        Cell(ql.line_no, c, k, x, y - k * LEADING, align, frag)
                    )
            elif value:  # an empty ref prints nothing
                cells.append(Cell(ql.line_no, c, 0, x, y, align, value))
        y -= len(frags) * LEADING + ROW_GAP

    rule_y = y + LEADING - 2
    footer_y = rule_y - LEADING - 4
    if footer_y < BOTTOM_MARGIN:
        raise PageOverflowError(
            f"{qid}: table ends at y={footer_y:.0f} pt, below the "
            f"{BOTTOM_MARGIN} pt margin; quote does not fit on one page"
        )
    rules.append(rule_y)
    footer = [
        (COLUMNS[5][1], footer_y, t(f"Total HT ({quote.currency})"), SIZE, "right"),
        (COLUMNS[6][1], footer_y, str(quote.total_ht), SIZE, "right"),
    ]
    return Layout(quote, header, cells, footer, rules, fragments)


def _draw(canvas: Canvas, x: float, y: float, text: str, size: float, align: str):
    canvas.setFont(FONT_NAME, size)
    if align == "right":
        canvas.drawRightString(x, y, text)
    else:
        canvas.drawString(x, y, text)


def render_pdf(lay: Layout, order: str, path: Path) -> None:
    """Draw the same layout; only the ORDER of the table cells differs."""
    if order == "rows":
        cells = sorted(lay.cells, key=lambda c: (c.row, c.col, c.frag))
    elif order == "columns":
        cells = sorted(lay.cells, key=lambda c: (c.col, c.row, c.frag))
    else:
        raise ValueError(f"unknown order: {order!r}")

    # invariant=1: no timestamps or random IDs, so reruns are byte-identical.
    canvas = Canvas(str(path), pagesize=A4, invariant=1)
    canvas.setLineWidth(0.5)
    for y in lay.rules:
        canvas.line(MARGIN_X, y, PAGE_W - MARGIN_X, y)
    for x, y, text, size, align in lay.header:
        _draw(canvas, x, y, text, size, align)
    for c in cells:
        _draw(canvas, c.x, c.y, c.text, SIZE, c.align)
    for x, y, text, size, align in lay.footer:
        _draw(canvas, x, y, text, size, align)
    canvas.save()


# --- checks (criteria 3, 4 and the criterion-7 report) -----------------------


def layout_cells(text: str) -> list[list[str]]:
    """Layout-mode text as non-empty lines, each split into cells on 2+ spaces."""
    rows = []
    for line in text.splitlines():
        cells = [c for c in (p.strip() for p in line.split("  ")) if c]
        if cells:
            rows.append(cells)
    return rows


def _leading_fragment(cell: str, remaining: str) -> str | None:
    """What is left of `remaining` once `cell` is consumed as its leading whole
    words, or None if `cell` is not such a prefix (a mid-word cut fails)."""
    if not remaining.startswith(cell):
        return None
    rest = remaining[len(cell) :]
    if rest == "":
        return ""
    return rest[1:] if rest.startswith(" ") else None


def find_misses(quote: Quote, layout_text: str) -> list[str]:
    """Every printed value of every line, checked as an exact cell on its row.

    Expected values come only from the quote record, through printable(); the
    renderer's own wrap() is deliberately not used, so a wrapping bug can't
    produce matching expectations. A substring test would pass by accident
    ("6" is inside "Q-2026-0006"), so:

    - a line's first row must have exactly the cells
      [line_no, ref (if any), <designation start>, quantity, unit, unit_price,
      line_total], in column order, where <designation start> is the
      designation's leading whole words;
    - each following row must be a single cell holding the next whole words,
      until the designation is used up.
    """
    rows = layout_cells(layout_text)
    misses: list[str] = []
    pos = 0
    for ql in quote.lines:
        r = ql.rendered
        n = ql.line_no
        designation = printable(r.designation)
        before = [str(n)] + ([printable(r.ref)] if printable(r.ref) else [])
        after = [
            str(r.quantity),
            printable(r.unit),
            str(r.unit_price),
            str(r.line_total),
        ]
        width = len(before) + 1 + len(after)

        anchor = next(
            (
                i
                for i in range(pos, len(rows))
                if len(rows[i]) == width
                and rows[i][: len(before)] == before
                and rows[i][len(before) + 1 :] == after
            ),
            None,
        )
        if anchor is None:
            misses.append(f"line {n}: no row with cells {before} + [...] + {after}")
            continue
        remaining = _leading_fragment(rows[anchor][len(before)], designation)
        if remaining is None:
            misses.append(
                f"line {n}: {rows[anchor][len(before)]!r} does not start {designation!r}"
            )
            pos = anchor + 1
            continue
        i = anchor + 1
        while remaining:
            row = rows[i] if i < len(rows) else None
            nxt = (
                _leading_fragment(row[0], remaining) if row and len(row) == 1 else None
            )
            if nxt is None:
                misses.append(f"line {n}: next fragment of {remaining!r} not in {row}")
                break
            remaining = nxt
            i += 1
        pos = i
    footer = [f"Total HT ({quote.currency})", str(quote.total_ht)]
    if footer not in rows[pos:]:
        misses.append(f"footer {footer} not found after the table")
    return misses


@dataclass
class PairResult:
    plain_differs: bool
    layout_identical: bool
    misses: dict[str, list[str]]  # order -> misses


def check_pair(quote: Quote, paths: dict[str, Path]) -> PairResult:
    plain, lay = {}, {}
    for order, path in paths.items():
        page = PdfReader(path).pages[0]
        plain[order] = page.extract_text()
        lay[order] = page.extract_text(extraction_mode="layout")
    return PairResult(
        plain_differs=plain["rows"] != plain["columns"],
        layout_identical=lay["rows"] == lay["columns"],
        misses={o: find_misses(quote, lay[o]) for o in ORDERS},
    )


def main(datadir: Path | None = None) -> None:
    datadir = datadir or PROJECT_ROOT / "data" / "generated"
    pdfdir = datadir / "pdfs"
    pdfdir.mkdir(exist_ok=True)
    stale = list(pdfdir.glob("*.pdf"))
    for p in stale:
        p.unlink()

    manifest = json.loads((datadir / "manifest.json").read_text(encoding="utf-8"))
    files = sorted((datadir / "quotes").glob("*.json"))
    quotes = [Quote.model_validate_json(f.read_text(encoding="utf-8")) for f in files]
    print(f"quotes read: {len(quotes)}  (manifest says {manifest['quotes']})")
    if len(quotes) != manifest["quotes"]:
        raise SystemExit("quote count differs from the manifest")

    written = 0
    wrapped = 0
    # rule name -> (quote_id, line_no, field, before, after printable())
    changed: dict[str, list[tuple[str, int, str, str, str]]] = {
        "characters above U+FFFF removed": [],
        "whitespace runs collapsed": [],
    }
    plain_differs = layout_identical = 0
    all_misses: list[str] = []

    for q in quotes:
        lay = layout(q)
        paths = {o: pdfdir / f"{q.quote_id}.{o}.pdf" for o in ORDERS}
        for order, path in paths.items():
            render_pdf(lay, order, path)
            written += 1

        wrapped += sum(len(f) > 1 for f in lay.fragments.values())
        for ql in q.lines:
            for field in ("ref", "designation", "unit"):
                before = getattr(ql.rendered, field)
                step1 = drop_astral(before)
                row = (q.quote_id, ql.line_no, field, before, printable(before))
                if step1 != before:
                    changed["characters above U+FFFF removed"].append(row)
                if collapse_whitespace(step1) != step1:
                    changed["whitespace runs collapsed"].append(row)

        res = check_pair(q, paths)
        plain_differs += res.plain_differs
        layout_identical += res.layout_identical
        for order, misses in res.misses.items():
            all_misses += [f"{q.quote_id}.{order}: {m}" for m in misses]

    on_disk = len(list(pdfdir.glob("*.pdf")))
    print(f"stale PDFs removed first: {len(stale)}")
    print(
        f"PDFs written: {written}  (expected 2 x {len(quotes)} = {2 * len(quotes)}; "
        f"on disk: {on_disk}) -> {pdfdir}"
    )
    print(f"pairs whose plain extract_text() differs: {plain_differs} / {len(quotes)}")
    for m in all_misses:
        print("  MISS", m)
    print(
        f"round-trip misses (layout mode, all fields, both orders): {len(all_misses)}"
    )

    print("--- report (not pass/fail) ---")
    print(f"pairs with identical layout-mode text: {layout_identical} / {len(quotes)}")
    print(f"designations that wrapped: {wrapped} / {sum(len(q.lines) for q in quotes)}")
    for rule, rows in changed.items():
        print(f"lines changed by printable(), {rule}: {len(rows)}")
        for qid, line_no, field, before, after in rows:
            print(
                f"  {qid} line {line_no} {field}:\n"
                f"    before {before!r}\n    after  {after!r}"
            )

    failures = []
    if written != 2 * len(quotes) or on_disk != written:
        failures.append("PDF count")
    if plain_differs != len(quotes):
        failures.append("plain text identical for some pair")
    if all_misses:
        failures.append(f"{len(all_misses)} round-trip misses")
    if failures:
        raise SystemExit("FAILED: " + "; ".join(failures))
    print("all checks passed")


if __name__ == "__main__":
    main()
