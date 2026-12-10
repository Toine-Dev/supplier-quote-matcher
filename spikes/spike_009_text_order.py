# /// script
# requires-python = ">=3.13"
# dependencies = [
#     "reportlab==5.1.3",
#     "pypdf==7.1.1",
#     "pypdfium2",
#     "pillow",
# ]
# ///
"""Spike for decision 009: same pixels, different text layer.

Draws one quote table twice with ReportLab's canvas -- identical coordinates,
different drawing order -- checks that the two pages are pixel-identical, then
prints the raw content stream and what pypdf extracts from each.

Run with:  uv run spike_009_text_order.py
The inline metadata above gives the script its own throwaway environment, so
nothing is added to the project's pyproject.toml.
"""

from pathlib import Path

import pypdfium2 as pdfium
from PIL import ImageChops
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

OUT = Path(__file__).parent / "out"

COLUMN_X = [50, 330, 400, 480]  # left edge of each column, in points (1 pt = 1/72 inch)
HEADER = ["Désignation", "Qté", "PU HT", "Montant HT"]
ROWS = [
    ["Amandes grillées salées 200 g", "12", "3,45", "41,40"],
    ["Huile d'olive vierge extra 1 L", "6", "8,90", "53,40"],
    ["Farine de blé T55 1 kg", "20", "1,15", "23,00"],
]
TOP_Y = 760  # PDF's y axis points UP from the bottom of the page
ROW_HEIGHT = 18


def cells():
    """Yield every cell as (row, col, x, y, text). The header is row 0."""
    for r, row in enumerate([HEADER, *ROWS]):
        y = TOP_Y - r * ROW_HEIGHT
        for c, text in enumerate(row):
            yield r, c, COLUMN_X[c], y, text


def render(path: Path, order: str) -> None:
    """Draw the same cells at the same positions; only the drawing ORDER differs."""
    items = list(cells())
    if order == "rows":
        items.sort(key=lambda t: (t[0], t[1]))  # row by row, left to right
    elif order == "columns":
        items.sort(key=lambda t: (t[1], t[0]))  # column by column, top to bottom
    else:
        raise ValueError(f"unknown order: {order!r}")

    # pageCompression=0 keeps the content stream human-readable.
    # invariant=1 removes timestamps/random IDs so reruns give byte-identical files.
    canvas = Canvas(str(path), pagesize=A4, pageCompression=0, invariant=1)
    canvas.setFont("Helvetica", 10)
    for _, _, x, y, text in items:
        canvas.drawString(x, y, text)
    canvas.save()


def pixels_identical(a: Path, b: Path) -> bool:
    """Rasterise page 1 of each PDF and compare every pixel."""
    images = []
    for path in (a, b):
        pdf = pdfium.PdfDocument(path)
        images.append(pdf[0].render(scale=2).to_pil())
        pdf.close()
    return ImageChops.difference(*images).getbbox() is None


def raw_stream(path: Path, max_lines: int = 14) -> str:
    data = PdfReader(path).pages[0].get_contents().get_data()
    return "\n".join(data.decode("latin-1").splitlines()[:max_lines])


def main() -> None:
    OUT.mkdir(exist_ok=True)
    rows_pdf, cols_pdf = OUT / "rows.pdf", OUT / "columns.pdf"
    render(rows_pdf, "rows")
    render(cols_pdf, "columns")

    same = pixels_identical(rows_pdf, cols_pdf)
    print(f"Pixel-identical pages: {same}")
    if not same:
        raise SystemExit("Control failed: the two pages differ visually. Stop here.")

    extracted = {}
    for path in (rows_pdf, cols_pdf):
        page = PdfReader(path).pages[0]
        plain = page.extract_text()
        layout = page.extract_text(extraction_mode="layout")
        extracted[path.name] = (plain, layout)
        print(f"\n===== {path.name}: raw content stream (first lines) =====")
        print(raw_stream(path))
        print(f"\n===== {path.name}: extract_text() =====")
        print(plain)
        print(f"\n===== {path.name}: extract_text(extraction_mode='layout') =====")
        print(layout)

    # Compare as strings, not by eye: whitespace differences are invisible in print().
    (plain_r, layout_r), (plain_c, layout_c) = extracted.values()
    print("\n===== verdicts =====")
    print(f"Plain outputs identical:  {plain_r == plain_c}")
    print(f"Layout outputs identical: {layout_r == layout_c}")


if __name__ == "__main__":
    main()
