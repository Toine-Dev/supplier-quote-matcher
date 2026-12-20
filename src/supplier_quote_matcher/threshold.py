"""Historical: superseded by `match` (decision 016), which sets and applies the
operating point. Kept as the record of the first measurement. Running it needs
data/generated/eval_results.parquet, written by an earlier `evaluate` run against the
author's database; that file is not published, so this module cannot run from a
fresh clone.

Can a similarity score decide when to trust a match?

This is the measurement that determines whether the confidence gate in
milestone 4 is buildable at all. If the scores of correct matches separate
from the scores of incorrect ones, a threshold exists and lines can be
auto-approved. If they overlap, retrieval score alone cannot support
abstention and another signal is needed.

Two candidate signals, answering different questions:

  top-1 similarity   "is anything in the catalogue similar to this line?"
  top1 - top2 margin "is one candidate clearly better than the next?"

The second is the one that should detect ambiguity: when two catalogue rows
are near-duplicates, both score highly and the margin collapses, while the
absolute similarity stays high and says nothing is wrong.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RESULTS = PROJECT_ROOT / "data" / "generated" / "eval_results.parquet"


def classify_outcome(row) -> str:
    """What the gate *should* do with this line.

    correct_unique -- one right answer and we ranked it first: auto-approve
    ambiguous      -- several indistinguishable candidates: route to a human,
                      even when top-1 is one of them, because picking one is
                      wrong (m-1)/m of the time
    absent         -- not in the catalogue: must not be matched
    wrong          -- present, but we ranked the wrong row first
    """
    if row["cls"] == "absent":
        return "absent"
    if row["cls"] == "ambiguous":
        return "ambiguous"
    return "correct_unique" if row["top1_code"] in row["truth_codes"] else "wrong"


def describe_scores(df: pd.DataFrame, column: str = "top1_similarity") -> pd.DataFrame:
    """Distribution of a signal per outcome group."""
    g = df.groupby("outcome")[column]
    out = g.agg(["count", "mean", "std", "min", "median", "max"])
    out["q05"] = g.quantile(0.05)
    out["q95"] = g.quantile(0.95)
    return out[["count", "mean", "std", "min", "q05", "median", "q95", "max"]]


def sweep(
    df: pd.DataFrame, column: str = "top1_similarity", steps: int = 60
) -> pd.DataFrame:
    """Confusion matrix at every threshold, from the gate's point of view.

    At threshold t the gate auto-approves every line scoring >= t. It cannot
    see the outcome class -- that is the whole difficulty -- so every
    auto-approved line that is not `correct_unique` is a false positive,
    whether it was absent, ambiguous, or simply mismatched.
    """
    lo, hi = df[column].min(), df[column].max()
    rows = []
    for i in range(steps + 1):
        t = lo + (hi - lo) * i / steps
        approved = df[column] >= t
        correct = df["outcome"] == "correct_unique"

        tp = int((approved & correct).sum())
        fp = int((approved & ~correct).sum())
        fn = int((~approved & correct).sum())
        tn = int((~approved & ~correct).sum())

        rows.append(
            {
                "threshold": t,
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "tn": tn,
                "precision": tp / (tp + fp) if (tp + fp) else float("nan"),
                "coverage": (tp + fp) / len(df),
                "recall": tp / (tp + fn) if (tp + fn) else float("nan"),
            }
        )
    return pd.DataFrame(rows)


def best_zero_error(sw: pd.DataFrame) -> pd.Series | None:
    """Highest coverage achievable with no false positives at all.

    This is the commercially decisive number: the share of lines that can be
    auto-approved without ever sending a wrong price to a supplier.
    """
    clean = sw[(sw["fp"] == 0) & (sw["tp"] > 0)]
    return clean.loc[clean["coverage"].idxmax()] if len(clean) else None


def coverage_at_precision(
    sw: pd.DataFrame, targets=(1.0, 0.999, 0.99, 0.95)
) -> pd.DataFrame:
    """Best coverage attainable at each precision target.

    Insisting on zero false positives is often unaffordable: the tails of the
    two score distributions overlap, so the only safe threshold sits far right
    and auto-approves almost nothing. The real conversation with a client is
    which error rate they will accept, and what coverage that buys -- which is
    this table.
    """
    rows = []
    for target in targets:
        ok = sw[(sw["precision"] >= target) & (sw["tp"] > 0)]
        if len(ok):
            best = ok.loc[ok["coverage"].idxmax()]
            rows.append(
                {
                    "precision_target": target,
                    "threshold": best["threshold"],
                    "coverage": best["coverage"],
                    "auto_approved": int(best["tp"] + best["fp"]),
                    "errors": int(best["fp"]),
                }
            )
        else:
            rows.append(
                {
                    "precision_target": target,
                    "threshold": float("nan"),
                    "coverage": 0.0,
                    "auto_approved": 0,
                    "errors": 0,
                }
            )
    return pd.DataFrame(rows)


def load(variant: str = "B") -> pd.DataFrame:
    df = pd.read_parquet(RESULTS)
    df = df[df["variant"] == variant].copy()
    df["outcome"] = df.apply(classify_outcome, axis=1)
    return df


def main(variant: str = "B") -> None:
    df = load(variant)
    print(f"variant {variant}: {len(df)} lines")
    print(df["outcome"].value_counts().to_string(), "\n")

    for col in ("top1_similarity", "margin"):
        if col not in df.columns:
            print(f"[{col} not in results -- re-run evaluate.py]\n")
            continue
        print(f"=== {col} by outcome ===")
        print(describe_scores(df, col).round(4).to_string(), "\n")

        sw = sweep(df, col)
        print(coverage_at_precision(sw).round(4).to_string(index=False), "\n")


if __name__ == "__main__":
    main()
