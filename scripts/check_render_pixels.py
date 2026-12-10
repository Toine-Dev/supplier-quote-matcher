# /// script
# requires-python = ">=3.13"
# dependencies = [
#     "pypdfium2",
#     "pillow",
# ]
# ///
"""Criterion 2 of the render piece: every rows/columns pair is pixel-identical.

Runs in its own throwaway environment (inline metadata above), so pypdfium2
and pillow stay out of the project's pyproject.toml.

Run:  uv run scripts/check_render_pixels.py [pdf_dir]
Default pdf_dir: data/generated/pdfs
"""

import sys
from pathlib import Path

import pypdfium2 as pdfium
from PIL import ImageChops

DEFAULT_DIR = Path(__file__).resolve().parents[1] / "data" / "generated" / "pdfs"


def page_image(path: Path):
    pdf = pdfium.PdfDocument(path)
    try:
        if len(pdf) != 1:
            raise SystemExit(f"{path.name}: {len(pdf)} pages, expected exactly 1")
        return pdf[0].render(scale=2).to_pil()
    finally:
        pdf.close()


def main() -> None:
    pdfdir = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DIR
    rows = sorted(pdfdir.glob("*.rows.pdf"))
    cols = sorted(pdfdir.glob("*.columns.pdf"))
    if not rows:
        raise SystemExit(f"no *.rows.pdf in {pdfdir}")

    unpaired = {p.name.removesuffix(".rows.pdf") for p in rows} ^ {
        p.name.removesuffix(".columns.pdf") for p in cols
    }
    pairs = [
        (r, r.with_name(r.name.replace(".rows.pdf", ".columns.pdf"))) for r in rows
    ]
    pairs = [(r, c) for r, c in pairs if c.exists()]
    differing = [
        r.name.removesuffix(".rows.pdf")
        for r, c in pairs
        if ImageChops.difference(page_image(r), page_image(c)).getbbox() is not None
    ]

    checked = len(pairs)
    print(f"pairs checked: {checked}  (rows: {len(rows)}, columns: {len(cols)})")
    print(f"pixel-identical pairs: {checked - len(differing)} / {checked}")
    for name in sorted(unpaired):
        print("  UNPAIRED", name)
    for name in differing:
        print("  DIFFERS ", name)
    if unpaired or differing:
        raise SystemExit("FAILED")
    print("all pairs pixel-identical")


if __name__ == "__main__":
    main()
