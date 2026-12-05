"""Generate synthetic supplier quotes with ground-truth labels.

Design note: the generator never parses its own output. Each line carries a
LineSpec recording what it *conveys*, structurally, and the truth rule reads
that rather than the rendered text. Parsing the rendered text would make the
answer key a matcher, and we would be evaluating a matcher against a matcher.

See docs/decisions.md.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from random import Random

import pandas as pd
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CATALOGUE = PROJECT_ROOT / "data" / "raw" / "catalogue.parquet"


def norm(s: str | None) -> str:
    """Normalise a string for the truth rule's equality test.

    Lowercase, strip accents, replace every non-alphanumeric character with a
    space, collapse runs of whitespace.

    This is a *declared rule*, written down so the answer key can be re-derived
    and checked by hand. It is deliberately crude: a definition, not a matcher.
    """
    if not s:
        return ""
    decomposed = unicodedata.normalize("NFKD", s)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    spaced = "".join(c if c.isalnum() else " " for c in stripped.lower())
    return " ".join(spaced.split())


def load_catalogue(path: Path | None = None) -> pd.DataFrame:
    """Load the catalogue, keeping only rows usable as a quote source.

    A row with no product name can never be referenced by a supplier, so it
    cannot be a source. It stays in the real catalogue (that is realistic);
    it just never generates a quote line.
    """
    df = pd.read_parquet(path or CATALOGUE)
    name = df["product_name"].astype("string").str.strip()
    keep = name.notna() & (name != "")
    df = df[keep].copy()
    df["product_name"] = name[keep]
    df["name_key"] = df["product_name"].map(norm)
    df["brand_key"] = df["brands"].astype("string").fillna("").map(norm)
    return df.reset_index(drop=True)


def split_holdout(
    df: pd.DataFrame, rng: Random, frac: float = 0.10
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split the catalogue into (live, held_out).

    Held-out rows are never loaded into the search index, so lines generated
    from them have ground truth `absent`. Holding out *real* rows beats
    inventing products: an absent line looks exactly like a present one, which
    is the only way to measure whether the system knows when to say nothing.
    """
    idx = list(df.index)
    rng.shuffle(idx)
    cut = int(len(idx) * frac)
    held_out = df.loc[sorted(idx[:cut])].copy()
    live = df.loc[sorted(idx[cut:])].copy()
    return live, held_out


@dataclass
class LineSpec:
    """The structured record of what a quote line conveys.

    `*_form` fields hold the value as rendered. `None` means the information
    was destroyed (the field is absent from the line), which is different from
    a field that was merely reworded.
    """

    source_code: str
    name_form: str
    brand_form: str | None
    ref_form: str = ""
    pack_form: str | None = None
    name_reduced: str | None = None
    corruptions: list[str] = field(default_factory=list)


@dataclass
class Corruption:
    tag: str
    fn: Callable[[LineSpec, pd.Series, Random], LineSpec]
    destroys_information: bool
    stresses: str  # "retrieval" | "extraction"


CORRUPTIONS: dict[str, Corruption] = {}


def corruption(tag: str, *, destroys: bool = False, stresses: str = "retrieval"):
    """Register a corruption. Adding one is a function plus this decorator."""

    def decorate(fn):
        CORRUPTIONS[tag] = Corruption(tag, fn, destroys, stresses)
        return fn

    return decorate


def apply_corruptions(spec: LineSpec, row: pd.Series, rng: Random, tags: list[str]):
    for tag in tags:
        spec = CORRUPTIONS[tag].fn(spec, row, rng)
        spec.corruptions.append(tag)
    return spec


def make_spec(row: pd.Series) -> LineSpec:
    """A pristine spec, before any corruption is applied."""
    brands = row["brands"]
    brand = None if pd.isna(brands) or not str(brands).strip() else str(brands).strip()
    return LineSpec(
        source_code=row["code"],
        name_form=row["product_name"],
        brand_form=brand,
    )


@corruption("name_exact")
def _name_exact(spec, row, rng):
    """Baseline: the designation carries the catalogue name verbatim."""
    return spec


@corruption("name_case")
def _name_case(spec, row, rng):
    """Supplier writes the designation in capitals. Measured: Almonds/ALMONDS."""
    spec.name_form = spec.name_form.upper()
    return spec


@corruption("name_deaccent")
def _name_deaccent(spec, row, rng):
    """Accents dropped. Measured: Clement vs Clément Faugier."""
    decomposed = unicodedata.normalize("NFKD", spec.name_form)
    spec.name_form = "".join(c for c in decomposed if not unicodedata.combining(c))
    return spec


@corruption("ref_exact")
def _ref_exact(spec, row, rng):
    """Supplier cites our barcode correctly."""
    spec.ref_form = spec.source_code
    return spec


@corruption("ref_absent", destroys=True)
def _ref_absent(spec, row, rng):
    """No reference at all: the designation is the only route."""
    spec.ref_form = ""
    return spec


@corruption("brand_omitted", destroys=True)
def _brand_omitted(spec, row, rng):
    """Brand dropped entirely. Can widen the answer from one code to several."""
    spec.brand_form = None
    return spec


def resolve(
    spec: LineSpec, live: pd.DataFrame, held_out_codes: set[str]
) -> tuple[str, list[str]]:
    """Determine the correct answer for a line. Declared rule, in order:

    1. The source row was held out            -> absent
    2. The reference survived intact          -> unique
    3. Otherwise, candidates are the live rows that match on the fields the
       line still conveys. One candidate -> unique; several -> ambiguous.
    """
    if spec.source_code in held_out_codes:
        return "absent", []

    if spec.ref_form and spec.ref_form == spec.source_code:
        return "unique", [spec.source_code]

    name_key = norm(spec.name_reduced or spec.name_form)
    cand = live[live["name_key"] == name_key]

    if spec.brand_form is not None:
        cand = cand[cand["brand_key"] == norm(spec.brand_form)]

    codes = sorted(cand["code"].tolist())

    if spec.source_code not in codes:
        # An invariant, not an expectation: a line must always be consistent
        # with the row it was generated from. If this fires, the corruptions
        # and the truth rule have drifted apart, and every metric downstream
        # would be quietly wrong. Fail loudly at generation time.
        raise AssertionError(
            f"truth rule lost its own source row {spec.source_code!r}; "
            f"corruptions={spec.corruptions}"
        )

    return ("unique" if len(codes) == 1 else "ambiguous"), codes


class Rendered(BaseModel):
    """One quote line exactly as it appears on the document.

    This doubles as the EXTRACTION TARGET for milestone 3: the extractor's job
    is to reproduce this object from the PDF. One schema in both directions
    makes a round-trip test possible, and makes it impossible for the
    extraction schema to disagree with what the documents actually contain.

    The Field descriptions are not decoration: when this model is handed to a
    structured-output call, they are serialised into the JSON schema sent to
    the model, so they function as instructions.
    """

    ref: str = Field(
        description="Reference exactly as cited by the supplier. Empty string "
        "if the line cites no reference. May be a barcode or the "
        "supplier's own internal code."
    )
    designation: str = Field(
        description="Product description as written on the line, verbatim, "
        "including any brand or packaging text."
    )
    quantity: int = Field(description="Number of units ordered.")
    unit: str = Field(description="Unit of sale, e.g. carton, boite, sachet, kg.")
    unit_price: Decimal = Field(
        description="Price per unit, excluding VAT (HT), as printed."
    )
    line_total: Decimal = Field(
        description="Line amount excluding VAT (HT), as printed. Should equal "
        "quantity multiplied by unit_price."
    )


class Truth(BaseModel):
    cls: str = Field(description="unique | ambiguous | absent")
    codes: list[str] = Field(description="Always a list, even when it holds one code")
    corruptions: list[str]
    source_code: str | None


class QuoteLine(BaseModel):
    line_no: int
    rendered: Rendered
    truth: Truth


CENTS = Decimal("0.01")
UNITS = ["carton", "boite", "sachet", "colis", "unite"]
QUANTITIES = [6, 12, 24, 36, 48, 96]


def money(value: Decimal) -> Decimal:
    """Round to two places, half up. Never let a float touch money."""
    return value.quantize(CENTS, rounding=ROUND_HALF_UP)


def render_designation(spec: LineSpec, rng: Random) -> str:
    """Assemble the designation text from the spec.

    The layout is varied deliberately -- suppliers do not agree on where the
    brand goes. This is free: the truth rule reads the spec, never this
    string, so rendering can be as messy as reality without any risk of
    corrupting the answer key.
    """
    name = spec.name_form
    if spec.brand_form is None:
        text = name
    else:
        text = rng.choice(
            [
                f"{name} - {spec.brand_form}",
                f"{spec.brand_form} {name}",
                f"{name} ({spec.brand_form})",
            ]
        )
    if spec.pack_form:
        text = f"{text} - {spec.pack_form}"
    return text


def render_line(spec: LineSpec, line_no: int, truth: Truth, rng: Random) -> QuoteLine:
    """Turn a spec into a line that looks like it came off a document."""
    quantity = rng.choice(QUANTITIES)
    # Stay inside Decimal end to end: pick cents as an integer, then scale.
    unit_price = money(Decimal(rng.randrange(45, 2600)) / Decimal(100))
    line_total = money(unit_price * quantity)

    return QuoteLine(
        line_no=line_no,
        rendered=Rendered(
            ref=spec.ref_form,
            designation=render_designation(spec, rng),
            quantity=quantity,
            unit=rng.choice(UNITS),
            unit_price=unit_price,
            line_total=line_total,
        ),
        truth=truth,
    )
