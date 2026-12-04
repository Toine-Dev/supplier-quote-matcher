"""Generate synthetic supplier quotes with ground-truth labels.

Design note: the generator never parses its own output. Each line carries a
LineSpec recording what it *conveys*, structurally, and the truth rule reads
that rather than the rendered text. Parsing the rendered text would make the
answer key a matcher, and we would be evaluating a matcher against a matcher.

See docs/decisions.md.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path
from random import Random

import pandas as pd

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
