"""Measure retrieval quality against the labelled evaluation set.

Written by hand rather than with a library evaluator. "I ran the built-in
evaluator" is something anyone can say; a labelled query set with recall@k per
failure mode and a stated interval is not.

Three answer classes need three treatments:

  unique     -- one correct code. recall@k is 0 or 1.
  ambiguous  -- a set of correct codes. recall@k is the fraction retrieved.
  absent     -- no correct code. recall@k is UNDEFINED and the line is
                excluded from the denominator. Scoring it 0 would understate
                the system; scoring it 1 would flatter it. Its top-1
                similarity is still recorded, because that is what decides
                whether a confidence gate is buildable.
"""

from __future__ import annotations

import json
from math import sqrt
from pathlib import Path
from random import Random

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]
QUOTES_DIR = PROJECT_ROOT / "data" / "generated" / "quotes"
RESULTS = PROJECT_ROOT / "data" / "generated" / "eval_results.parquet"

K_VALUES = (1, 3, 5, 10)
MAX_K = max(K_VALUES)


def recall_at_k(
    retrieved: list[str], truth_codes: list[str], k: int, cls: str
) -> float | None:
    """Fraction of the correct codes appearing in the top k.

    Returns None for `absent` lines, where recall is undefined: the relevant
    set is empty, so the denominator does not exist.
    """
    if cls == "absent" or not truth_codes:
        return None
    hits = len(set(retrieved[:k]) & set(truth_codes))
    return hits / len(truth_codes)


def wilson_ci(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion.

    Correct at the boundary, which is the whole reason it is here: 30
    successes out of 30 gives roughly [0.886, 1.0], not [1.0, 1.0]. The
    normal approximation and the percentile bootstrap both collapse to zero
    width there and would assert certainty nobody has.
    """
    if n == 0:
        return (float("nan"), float("nan"))
    p = successes / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z / d * sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (max(0.0, centre - half), min(1.0, centre + half))


def bootstrap_ci(
    values: list[float], confidence: float = 0.95, draws: int = 2000, seed: int = 7
) -> tuple[float, float]:
    """Percentile bootstrap interval for the mean of bounded values.

    Used for modes containing `ambiguous` lines, where recall is fractional
    (0, 1/3, 2/3, 1) and the quantity is not a proportion at all.
    """
    if not values:
        return (float("nan"), float("nan"))
    rng = Random(seed)
    n = len(values)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(draws))
    lo = means[int((1 - confidence) / 2 * draws)]
    hi = means[int((1 + confidence) / 2 * draws) - 1]
    return (lo, hi)


def interval(values: list[float]) -> tuple[float, float, str]:
    """Pick the right interval for the data, and say which was used.

    Binary values are a proportion -> Wilson, which behaves at the boundary.
    Fractional values are not -> bootstrap, which assumes almost nothing.
    """
    if values and all(v in (0.0, 1.0) for v in values):
        lo, hi = wilson_ci(int(sum(values)), len(values))
        return lo, hi, "wilson"
    lo, hi = bootstrap_ci(values)
    return lo, hi, "bootstrap"


def load_lines(quotes_dir: Path | None = None) -> list[dict]:
    """Flatten every quote into a list of lines with their labels."""
    rows = []
    for path in sorted((quotes_dir or QUOTES_DIR).glob("*.json")):
        quote = json.loads(path.read_text(encoding="utf-8"))
        for line in quote["lines"]:
            rows.append(
                {
                    "quote_id": quote["quote_id"],
                    "line_no": line["line_no"],
                    "designation": line["rendered"]["designation"],
                    "ref": line["rendered"]["ref"],
                    "mode": line["truth"]["corruptions"][0],
                    "cls": line["truth"]["cls"],
                    "truth_codes": line["truth"]["codes"],
                }
            )
    return rows


def run_variant(
    conn,
    lines: list[dict],
    vectors: dict[str, list[float]],
    variant: str,
    model: str,
    use_reference: bool = False,
) -> pd.DataFrame:
    """Retrieve for every line and score it. One search at MAX_K serves all k."""
    from .retrieve import retrieve

    out = []
    for line in lines:
        cands = retrieve(
            conn,
            ref=line["ref"],
            designation=line["designation"],
            qvec=vectors[line["designation"]],
            variant=variant,
            model=model,
            k=MAX_K,
            use_reference=use_reference,
        )
        codes = [c.code for c in cands]

        row = {
            **{key: line[key] for key in ("quote_id", "line_no", "mode", "cls")},
            "variant": variant,
            "designation": line["designation"],
            "n_truth": len(line["truth_codes"]),
            "truth_codes": line["truth_codes"],
            "top1_similarity": cands[0].similarity if cands else float("nan"),
            "top2_similarity": cands[1].similarity if len(cands) > 1 else float("nan"),
            "margin": (cands[0].similarity - cands[1].similarity)
            if len(cands) > 1
            else float("nan"),
            "top1_code": codes[0] if codes else None,
            "path": cands[0].path if cands else None,
        }
        for k in K_VALUES:
            row[f"recall@{k}"] = recall_at_k(codes, line["truth_codes"], k, line["cls"])
        out.append(row)

    return pd.DataFrame(out)


def summarise(df: pd.DataFrame, k: int = 5) -> pd.DataFrame:
    """Per variant and mode: mean recall@k with an interval.

    `absent` lines carry NaN recall and are dropped, so the denominator is
    the number of scorable lines, not the number of lines.
    """
    col = f"recall@{k}"
    rows = []
    for (variant, mode), grp in df.groupby(["variant", "mode"], sort=True):
        values = grp[col].dropna().tolist()
        lo, hi, method = interval(values)
        rows.append(
            {
                "variant": variant,
                "mode": mode,
                "n": len(values),
                col: (sum(values) / len(values)) if values else float("nan"),
                "ci_lo": lo,
                "ci_hi": hi,
                "method": method,
            }
        )
    return pd.DataFrame(rows)


def pivot_modes(summary: pd.DataFrame, k: int = 5) -> pd.DataFrame:
    return summary.pivot(index="mode", columns="variant", values=f"recall@{k}")


def main(k: int = 5, use_reference: bool = False) -> None:
    from .config import Settings
    from .db import connect, verify_embeddings

    # Local import: extract imports evaluate at module level, so a top-level one would loop.
    from .extract import openai_client
    from .retrieve import embed_queries

    settings = Settings()
    model = settings.embedding_model
    client = openai_client()  # 60 s timeout, 2 retries, as in the API

    lines = load_lines()
    print(f"{len(lines)} evaluation lines")

    frames = []
    with connect(settings) as conn:
        # Before anything is measured -- and before any query embedding is
        # paid for. An incomplete index does not crash the evaluation, it
        # quietly lowers every recall figure, which is the failure mode most
        # likely to be mistaken for a genuine result.
        verify_embeddings(conn)

        vectors = embed_queries(
            conn, [line["designation"] for line in lines], client, model
        )
        print(f"{len(vectors)} distinct queries embedded or cached")
        for variant in ("A", "B", "C"):
            frames.append(
                run_variant(conn, lines, vectors, variant, model, use_reference)
            )

    df = pd.concat(frames, ignore_index=True)
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(RESULTS)

    summary = summarise(df, k)
    print(f"\nrecall@{k} by mode and variant\n")
    print(pivot_modes(summary, k).round(3).to_string())

    print("\nwith 95% intervals\n")
    for _, r in summary.sort_values(["mode", "variant"]).iterrows():
        print(
            f"  {r['mode']:20s} {r['variant']}  n={r['n']:3d}  "
            f"{r[f'recall@{k}']:.3f}  [{r['ci_lo']:.3f}, {r['ci_hi']:.3f}]"
            f"  ({r['method']})"
        )

    scorable = df[df["cls"] != "absent"]
    print("\nunweighted mean across modes (NOT a production estimate):")
    for variant in ("A", "B", "C"):
        v = summary[summary["variant"] == variant][f"recall@{k}"]
        print(f"  {variant}: {v.mean():.3f}")
    print(f"\nscorable lines: {len(scorable) // 3} of {len(lines)} per variant")
    print(f"written: {RESULTS.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
