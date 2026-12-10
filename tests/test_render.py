"""Tests for the PDF renderer (decision 009).

Quotes here are made up, so the tests don't depend on data/. Every expected
string is written by hand, never taken from the renderer's output.
"""

import subprocess
import sys
from decimal import Decimal

import pytest
from pypdf import PdfReader

from supplier_quote_matcher.generate import QuoteLine, Rendered, Truth
from supplier_quote_matcher.render import (
    PageOverflowError,
    check_pair,
    find_misses,
    layout,
    printable,
    render_pdf,
    wrap,
)

LONG = (
    "Cerise et Chocolat Noir Barres tenders de cereales entieres "
    "(Kashi Solana Beach California)"
)


def make_quote(designations, refs=None):
    from supplier_quote_matcher.generate import Quote

    refs = refs or [""] * len(designations)
    lines = [
        QuoteLine(
            line_no=i,
            rendered=Rendered(
                ref=ref,
                designation=d,
                quantity=12,
                unit="carton",
                unit_price=Decimal("3.45"),
                line_total=Decimal("41.40"),
            ),
            truth=Truth(
                cls="unique", codes=["0001"], corruptions=[], source_code="0001"
            ),
        )
        for i, (d, ref) in enumerate(zip(designations, refs, strict=True), start=1)
    ]
    return Quote(
        quote_id="Q-TEST-0001",
        supplier="Fournisseur Test",
        issue_date="2026-12-10",
        total_ht=Decimal("82.80"),
        lines=lines,
    )


def test_printable_drops_astral_only():
    assert printable("Kashi \U0001f1fa\U0001f1f8Solana") == "Kashi Solana"
    assert printable("Crème brûlée d’Ñandú") == "Crème brûlée d’Ñandú"


def test_printable_collapses_whitespace():
    assert printable("  Foods Co.  Ltd.\t Coco \n") == "Foods Co. Ltd. Coco"
    # emoji removed first, so no double space is left where it stood
    assert printable("Kashi \U0001f1fa\U0001f1f8 Solana") == "Kashi Solana"


def test_double_spaced_designation_round_trips(tmp_path):
    """The record keeps its double space; the page and the check both use
    printable(), so the line is found as whole cells in both orders."""
    q = make_quote(["Foco, Thai Agri Foods Co.  Ltd. Coconut Water", "Brownie  par 8"])
    lay = layout(q)
    paths = {o: tmp_path / f"{o}.pdf" for o in ("rows", "columns")}
    for o, p in paths.items():
        render_pdf(lay, o, p)
    assert check_pair(q, paths).misses == {"rows": [], "columns": []}


def test_missing_bmp_glyph_raises():
    with pytest.raises(ValueError, match="U\\+4E2D"):
        layout(make_quote(["Thé 中"]))


def test_overflow_raises():
    with pytest.raises(PageOverflowError):
        layout(make_quote([LONG] * 40))


def test_long_designation_wraps_without_loss():
    frags = wrap(LONG)
    assert len(frags) > 1
    assert " ".join(frags) == LONG


def test_word_wider_than_column_raises():
    with pytest.raises(ValueError, match="wider than the column"):
        wrap("W" * 60)


def test_orders_differ_in_plain_text_and_round_trip(tmp_path):
    q = make_quote([LONG, "Compote"], refs=["0014800001808", ""])
    lay = layout(q)
    paths = {o: tmp_path / f"{o}.pdf" for o in ("rows", "columns")}
    for o, p in paths.items():
        render_pdf(lay, o, p)
    res = check_pair(q, paths)
    assert res.plain_differs
    assert res.misses == {"rows": [], "columns": []}


def test_find_misses_catches_a_dropped_word(tmp_path):
    """The check must fail when the page lacks a word the record has."""
    printed = make_quote([LONG])
    render_pdf(layout(printed), "rows", tmp_path / "r.pdf")
    text = PdfReader(tmp_path / "r.pdf").pages[0].extract_text(extraction_mode="layout")
    record = make_quote([LONG + " Extra"])
    assert find_misses(record, text)


SCRIPT = """
import sys
from pathlib import Path
sys.path.insert(0, {tests!r})
from test_render import make_quote, LONG
from supplier_quote_matcher.render import layout, render_pdf
render_pdf(layout(make_quote([LONG, "Compote"])), "columns", Path(sys.argv[1]))
"""


def test_byte_identical_across_processes(tmp_path):
    from pathlib import Path

    script = SCRIPT.format(tests=str(Path(__file__).parent))
    outs = []
    for seed in ("1", "2"):
        out = tmp_path / f"{seed}.pdf"
        subprocess.run(
            [sys.executable, "-c", script, str(out)],
            check=True,
            env={"PYTHONHASHSEED": seed, "PATH": ""},
        )
        outs.append(out.read_bytes())
    assert outs[0] == outs[1]
