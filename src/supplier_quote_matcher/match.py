"""Match every extracted quote line, gate it, and measure the gate honestly.

For each line, one decision: approve a catalogue code automatically, or send
the line to a person with a reason and the top-3 candidates. `decide()` makes
that decision and is pure (no database), so the API can reuse it.

Measurement rules (decision 011, and the milestone-4 brief):

  * The margin threshold is chosen ONLY on the 190 tuning lines' vector path.
    The 510 test lines never influence it.
  * The tuning/test split is written once to `eval/split.json` and read
    afterwards, never recomputed. The chosen operating point is written once to
    `eval/operating_point.json`; a later run must reproduce it exactly.
  * An automatic approval is correct ONLY on a `unique` line whose approved
    code is the truth code. Approving an ambiguous line (even with one of the
    twins) or an absent line is an error: abstaining is right there.

Nothing is spent by default. Without --pay, missing query embeddings are
counted, the cost is estimated, and the run stops.

    uv run python -m supplier_quote_matcher.match          (estimate, or $0 rerun)
    uv run python -m supplier_quote_matcher.match --pay    (embed missing queries)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .evaluate import recall_at_k, wilson_ci
from .retrieve import Candidate

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GENERATED = PROJECT_ROOT / "data" / "generated"
QUOTES_DIR = GENERATED / "quotes"
EXTRACTIONS_DIR = GENERATED / "extractions" / "layout"
MANIFEST = GENERATED / "manifest.json"
GATE_DIR = GENERATED / "gate"
EVAL_DIR = PROJECT_ROOT / "eval"
SPLIT_FILE = EVAL_DIR / "split.json"
OPERATING_POINT_FILE = EVAL_DIR / "operating_point.json"
ARCHIVE_DIR = (
    PROJECT_ROOT.parent
    / "supplier-quote-matcher-archive"
    / "generated-190-seed20261204"
)

VARIANT = "B"  # decision 010
TOP_K = 10
GUARD_K = 5
TARGETS = (0.95, 0.98, 0.99)
OPERATING_TARGET = 0.99

# Audited constants, from decision 014: the archived set had 30 lines per mode,
# 20 for ambiguous_targeted and absent. Not derived from any code checked here.
TUNING_BY_MODE = {
    "absent": 20,
    "ambiguous_targeted": 20,
    "baseline_name": 30,
    "baseline_ref": 30,
    "brand_omitted": 30,
    "name_case": 30,
    "name_deaccent": 30,
}
TUNING_LINES = 190
TEST_LINES = 510

AUTO = "auto"
HUMAN = "human"
BARCODE = "barcode"
VECTOR = "vector"
R_DISAGREE = "barcode disagrees with description"
R_NO_DESC = "barcode found, no description"
R_NOT_FOUND = "barcode not in catalogue"
R_LOW_MARGIN = "low margin"
REASONS = (R_DISAGREE, R_NO_DESC, R_NOT_FOUND, R_LOW_MARGIN)


# --------------------------------------------------------------------------
# GTIN normalisation
# --------------------------------------------------------------------------

GTIN_LENGTHS = (8, 12, 13, 14)


def gs1_check_ok(digits: str) -> bool:
    """GS1 mod-10 check digit: weights 3,1,3,1... from the right, check excluded."""
    body, check = digits[:-1], int(digits[-1])
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(body[::-1]))
    return (10 - total % 10) % 10 == check


def gtin14(code: str) -> str | None:
    """The GTIN-14 form of a code, or None when the code is not a valid GTIN.

    Padded only when every safeguard holds: ASCII digits only, a GTIN length,
    and a correct check digit. Anything else (a 5-digit supplier SKU, a code
    with a wrong check digit) is compared as an exact string, never padded.
    """
    if not (code.isascii() and code.isdigit() and len(code) in GTIN_LENGTHS):
        return None
    if not gs1_check_ok(code):
        return None
    return code.zfill(14)


@dataclass(frozen=True)
class CatalogueHit:
    code: str
    has_description: bool
    how: str  # "exact" | "gtin14"


class CatalogueIndex:
    """Exact reference lookup, exact string first, then GTIN-14."""

    def __init__(self, rows: list[tuple[str, bool]]):
        self.exact: dict[str, bool] = {}
        self.by_gtin: dict[str, str] = {}
        for code, has_description in rows:
            self.exact[code] = has_description
            key = gtin14(code)
            if key is None:
                continue
            if key in self.by_gtin:
                raise AssertionError(
                    f"catalogue codes {self.by_gtin[key]!r} and {code!r} are equal "
                    f"after GTIN-14 normalisation ({key}); lookup would be ambiguous"
                )
            self.by_gtin[key] = code

    def lookup(self, ref: str) -> CatalogueHit | None:
        ref = ref.strip()
        if not ref:
            return None
        if ref in self.exact:
            return CatalogueHit(ref, self.exact[ref], "exact")
        key = gtin14(ref)
        if key is not None and key in self.by_gtin:
            code = self.by_gtin[key]
            return CatalogueHit(code, self.exact[code], "gtin14")
        return None


# --------------------------------------------------------------------------
# The decision (pure)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    route: str  # AUTO | HUMAN
    path: str  # BARCODE | VECTOR
    approved_code: str | None
    reason: str | None
    margin: float | None
    top3: tuple[tuple[str, float], ...]
    barcode_code: str | None = None


def margin_of(candidates: list[Candidate]) -> float | None:
    if len(candidates) < 2:
        return None
    return candidates[0].similarity - candidates[1].similarity


def decide(
    ref: str,
    hit: CatalogueHit | None,
    candidates: list[Candidate],
    threshold: float | None,
    guard_k: int = GUARD_K,
) -> Decision:
    """Route one line. `candidates` are the vector candidates for its description.

    threshold=None means no threshold reached the precision target, so the
    vector path approves nothing.
    """
    top3 = tuple((c.code, c.similarity) for c in candidates[:3])
    margin = margin_of(candidates)

    def human(path: str, reason: str, barcode: str | None = None) -> Decision:
        return Decision(HUMAN, path, None, reason, margin, top3, barcode)

    if ref.strip():
        if hit is None:
            return human(BARCODE, R_NOT_FOUND)
        if not hit.has_description:
            return human(BARCODE, R_NO_DESC, hit.code)
        if hit.code in {c.code for c in candidates[:guard_k]}:
            return Decision(AUTO, BARCODE, hit.code, None, margin, top3, hit.code)
        return human(BARCODE, R_DISAGREE, hit.code)

    if margin is not None and threshold is not None and margin >= threshold:
        return Decision(AUTO, VECTOR, candidates[0].code, None, margin, top3)
    return human(VECTOR, R_LOW_MARGIN)


def is_correct_auto(decision: Decision, cls: str, truth_codes: list[str]) -> bool:
    """Correct only on a unique line whose approved code is the truth code."""
    return (
        decision.route == AUTO
        and cls == "unique"
        and decision.approved_code in truth_codes
    )


def select_threshold(
    margins: list[float | None], correct: list[bool], target: float
) -> float | None:
    """Lowest observed margin whose approvals (margin >= t) reach `target`.

    `correct[i]` says whether approving line i would be correct. Precision is
    compared as an exact fraction, so 99/100 meets 0.99 without float noise.
    Returns None when no threshold qualifies.
    """
    goal = Fraction(str(target))
    for t in sorted({m for m in margins if m is not None}):
        approved = [
            ok
            for m, ok in zip(margins, correct, strict=True)
            if m is not None and m >= t
        ]
        if approved and Fraction(sum(approved), len(approved)) >= goal:
            return t
    return None


# --------------------------------------------------------------------------
# Records, extractions, split
# --------------------------------------------------------------------------


def load_records(quotes_dir: Path) -> list[dict]:
    """Every record line, with its answer key, in file order."""
    out = []
    for path in sorted(quotes_dir.glob("*.json")):
        quote = json.loads(path.read_text(encoding="utf-8"))
        for line in quote["lines"]:
            out.append(
                {
                    "key": (quote["quote_id"], line["line_no"]),
                    "rendered": line["rendered"],
                    "truth": line["truth"],
                    "mode": line["truth"]["corruptions"][0],
                    "cls": line["truth"]["cls"],
                    "codes": list(line["truth"]["codes"]),
                }
            )
    return out


def content_key(line: dict) -> str:
    return json.dumps(
        {"rendered": line["rendered"], "truth": line["truth"]},
        sort_keys=True,
        ensure_ascii=False,
    )


def load_extracted(extractions_dir: Path) -> dict[tuple[str, int], dict]:
    """Layout-mode extractions, keyed by (quote_id, line_no).

    Layout text is identical in both drawing orders (decision 015), so `rows`
    is read and `columns` must agree with it exactly.
    """
    out: dict[tuple[str, int], dict] = {}
    for rows_path in sorted(extractions_dir.glob("*.rows.json")):
        cols_path = rows_path.with_name(rows_path.name.replace(".rows.", ".columns."))
        rows = json.loads(rows_path.read_text(encoding="utf-8"))
        cols = json.loads(cols_path.read_text(encoding="utf-8"))
        for doc in (rows, cols):
            if doc["failure"] is not None:
                raise AssertionError(f"{doc['quote_id']}: extraction failed")
        if rows["extracted"]["lines"] != cols["extracted"]["lines"]:
            raise AssertionError(f"{rows['quote_id']}: rows and columns disagree")
        for line in rows["extracted"]["lines"]:
            key = (rows["quote_id"], line["line_no"])
            out[key] = {
                "ref": line["rendered"]["ref"],
                "designation": line["rendered"]["designation"],
            }
    return out


def verify_archive(archive: Path) -> str:
    """Check every SHA256SUMS entry; return the sha256 of SHA256SUMS itself."""
    sums = archive / "SHA256SUMS"
    entries = 0
    for row in sums.read_text(encoding="utf-8").splitlines():
        if not row.strip():
            continue
        digest, name = row.split(maxsplit=1)
        actual = hashlib.sha256((archive / name.lstrip("*")).read_bytes()).hexdigest()
        if actual != digest:
            raise AssertionError(f"archive file {name} does not match SHA256SUMS")
        entries += 1
    if entries == 0:
        raise AssertionError("archive SHA256SUMS is empty")
    return hashlib.sha256(sums.read_bytes()).hexdigest()


def build_split(records: list[dict], archive: Path) -> dict:
    """Tuning = the archived 190 lines, matched by content; test = the rest."""
    sums_sha = verify_archive(archive)
    archived = load_records(archive / "quotes")
    archive_manifest = json.loads((archive / "manifest.json").read_text("utf-8"))
    if archive_manifest["lines_by_mode"] != TUNING_BY_MODE:
        raise AssertionError("archive manifest disagrees with decision 014's counts")

    by_content = {content_key(r): r["key"] for r in records}
    if len(by_content) != len(records):
        raise AssertionError("current records contain duplicate line contents")
    tuning = []
    for line in archived:
        key = by_content.get(content_key(line))
        if key is None:
            raise AssertionError(f"archived line {line['key']} not in current data")
        tuning.append(key)
    tuning_set = set(tuning)
    test = [r["key"] for r in records if r["key"] not in tuning_set]
    return {
        "archive": {
            "dir": "../supplier-quote-matcher-archive/generated-190-seed20261204",
            "sha256sums_sha256": sums_sha,
        },
        "rule": "tuning = archived 190-line set matched by content "
        "(rendered + truth); test = every other line",
        "test": sorted([list(k) for k in test]),
        "tuning": sorted([list(k) for k in tuning]),
    }


def expected_by_mode(manifest: dict) -> dict[str, dict[str, int]]:
    total = manifest["lines_by_mode"]
    if set(total) != set(TUNING_BY_MODE):
        raise AssertionError("manifest modes differ from decision 014's modes")
    return {
        "tuning": dict(TUNING_BY_MODE),
        "test": {m: total[m] - TUNING_BY_MODE[m] for m in sorted(total)},
    }


def validate_split(split: dict, records: list[dict], manifest: dict) -> None:
    tuning = {tuple(k) for k in split["tuning"]}
    test = {tuple(k) for k in split["test"]}
    if len(tuning) != TUNING_LINES or len(split["tuning"]) != TUNING_LINES:
        raise AssertionError(f"split has {len(split['tuning'])} tuning lines")
    if len(test) != TEST_LINES or len(split["test"]) != TEST_LINES:
        raise AssertionError(f"split has {len(split['test'])} test lines")
    if tuning & test:
        raise AssertionError("tuning and test overlap")
    current = {r["key"] for r in records}
    unknown = (tuning | test) - current
    if unknown:
        raise AssertionError(f"split keys not in current data: {sorted(unknown)[:3]}")
    if tuning | test != current:
        raise AssertionError("split does not cover every current line")
    expected = expected_by_mode(manifest)
    mode_of = {r["key"]: r["mode"] for r in records}
    for name, keys in (("tuning", tuning), ("test", test)):
        got = dict(sorted(Counter(mode_of[k] for k in keys).items()))
        if got != expected[name]:
            raise AssertionError(f"{name} per-mode counts {got} != {expected[name]}")


def ensure_split(path: Path, records: list[dict], manifest: dict, archive: Path):
    """Read the split; build and write it only if it does not exist yet."""
    if path.exists():
        split = json.loads(path.read_text(encoding="utf-8"))
        created = False
    else:
        split = build_split(records, archive)
        validate_split(split, records, manifest)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump(split), encoding="utf-8")
        created = True
    validate_split(split, records, manifest)
    return split, created


def dump(obj) -> str:
    return json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


# --------------------------------------------------------------------------
# Evaluation (in memory)
# --------------------------------------------------------------------------


@dataclass
class Line:
    key: tuple[str, int]
    split: str
    mode: str
    cls: str
    codes: list[str]
    ref: str
    designation: str
    hit: CatalogueHit | None
    candidates: list[Candidate]


def decide_all(lines: list[Line], threshold: float | None) -> list[Decision]:
    return [decide(ln.ref, ln.hit, ln.candidates, threshold) for ln in lines]


def gate_stats(lines: list[Line], decisions: list[Decision]) -> dict:
    """Coverage and precision, overall and per path."""
    out = {}
    for name, keep in (
        ("all", lambda d: True),
        (BARCODE, lambda d: d.path == BARCODE),
        (VECTOR, lambda d: d.path == VECTOR),
    ):
        pairs = [(ln, d) for ln, d in zip(lines, decisions, strict=True) if keep(d)]
        auto = [(ln, d) for ln, d in pairs if d.route == AUTO]
        correct = sum(is_correct_auto(d, ln.cls, ln.codes) for ln, d in auto)
        lo, hi = wilson_ci(correct, len(auto))
        out[name] = {
            "lines": len(pairs),
            "auto": len(auto),
            "correct": correct,
            "errors": len(auto) - correct,
            "coverage": len(auto) / len(pairs) if pairs else None,
            "precision": correct / len(auto) if auto else None,
            "precision_ci": [lo, hi] if auto else None,
        }
    return out


def choose(lines: list[Line], target: float) -> float | None:
    """Threshold from the tuning lines' vector path, and nothing else."""
    tuning_vector = [ln for ln in lines if ln.split == "tuning" and not ln.ref.strip()]
    margins = [margin_of(ln.candidates) for ln in tuning_vector]
    correct = [
        bool(ln.candidates) and ln.cls == "unique" and ln.candidates[0].code in ln.codes
        for ln in tuning_vector
    ]
    return select_threshold(margins, correct, target)


def twin_keys(rows: list[tuple[str, str | None, str | None]]) -> dict[str, tuple]:
    """code -> (norm(name), norm(brand)): the answer key's own ambiguity rule."""
    from .generate import norm

    return {
        code: (norm(name), norm(brands or ""))
        for code, name, brands in rows
        if name is not None and name.strip()
    }


def guard_test(
    lines: list[Line], index: CatalogueIndex, twins: dict[str, tuple]
) -> dict:
    """Give each barcode line every other barcode line's barcode, in memory.

    Pairs whose truth codes are twins (or equal) are skipped: there the
    "wrong" barcode names an indistinguishable product. Intervals are on
    lines, not swaps, because each line is reused in many swaps.
    """
    barcode_lines = [ln for ln in lines if ln.ref.strip()]
    out = {}
    for split in ("tuning", "test"):
        own = [ln for ln in barcode_lines if ln.split == split]
        swaps = caught = all_caught = blocked = 0
        for ln in own:
            mine = ln.codes[0]
            line_swaps = line_caught = 0
            for other in barcode_lines:
                theirs = other.codes[0]
                if other is ln or theirs == mine:
                    continue
                if twins.get(theirs) is not None and twins.get(theirs) == twins.get(
                    mine
                ):
                    continue
                d = decide(other.ref, index.lookup(other.ref), ln.candidates, None)
                line_swaps += 1
                line_caught += d.route == HUMAN
            swaps += line_swaps
            caught += line_caught
            all_caught += line_swaps > 0 and line_caught == line_swaps
            original = decide(ln.ref, ln.hit, ln.candidates, None)
            blocked += original.route == HUMAN
        n = len(own)
        out[split] = {
            "barcode_lines": n,
            "swaps": swaps,
            "swaps_caught": caught,
            "lines_all_swaps_caught": all_caught,
            "lines_all_swaps_caught_ci": list(wilson_ci(all_caught, n)),
            "correct_wrongly_blocked": blocked,
            "correct_wrongly_blocked_ci": list(wilson_ci(blocked, n)),
        }
    return out


def recall1_extracted(lines: list[Line]) -> dict:
    """Vector-only recall@1 (variant B) on the tuning lines, extracted text."""
    values = []
    for ln in lines:
        if ln.split != "tuning":
            continue
        r = recall_at_k([c.code for c in ln.candidates], ln.codes, 1, ln.cls)
        if r is not None:
            values.append(r)
    return {"n": len(values), "recall@1": sum(values) / len(values)}


def recall1_archived(archive: Path) -> dict | None:
    path = archive / "eval_results.parquet"
    if not path.exists():
        return None
    import pandas as pd

    df = pd.read_parquet(path)
    v = df[df["variant"] == VARIANT]["recall@1"].dropna()
    return {"n": len(v), "recall@1": float(v.mean())}


# --------------------------------------------------------------------------
# Database side
# --------------------------------------------------------------------------


def estimate(texts: list[str]) -> dict:
    """Upper bound: ~3 characters per token is pessimistic for this text."""
    from .embed import USD_PER_MTOK
    from .retrieve import EMBED_BATCH

    tokens = sum(len(t) // 3 + 1 for t in texts)
    return {
        "texts": len(texts),
        "requests": math.ceil(len(texts) / EMBED_BATCH),
        "tokens_upper_bound": tokens,
        "usd_upper_bound": tokens / 1_000_000 * USD_PER_MTOK,
    }


def catalogue_index(conn) -> tuple[CatalogueIndex, list[tuple]]:
    """The reference index, and the (code, product_name, brands) rows it came from."""
    cat_rows = conn.execute(
        "SELECT code, product_name, brands FROM catalogue ORDER BY code"
    ).fetchall()
    index = CatalogueIndex(
        [(code, name is not None and name.strip() != "") for code, name, _ in cat_rows]
    )
    return index, cat_rows


def uncached_texts(conn, texts: list[str], model: str) -> list[str]:
    """The texts, in the given order, that have no cached query embedding."""
    cached = {
        t
        for (t,) in conn.execute(
            "SELECT text FROM query_embedding WHERE model = %s AND text = ANY(%s)",
            (model, texts),
        ).fetchall()
    }
    return [t for t in texts if t not in cached]


def candidates_by_text(
    conn, texts: list[str], client, model: str
) -> dict[str, list[Candidate]]:
    """Top-K vector candidates per text. Embeds what is missing (needs a client)."""
    from .retrieve import embed_queries, search_vector

    vectors = embed_queries(conn, texts, client, model)
    # Order exactly as the SQL returns it: ties are broken by code there,
    # before LIMIT (retrieve.search_vector). No re-sort here.
    return {t: search_vector(conn, vectors[t], VARIANT, model, k=TOP_K) for t in texts}


def match_lines(
    lines: list[tuple[str, str]],
    threshold: float | None,
    index: CatalogueIndex,
    by_text: dict[str, list[Candidate]],
) -> list[Decision]:
    """One document's (ref, designation) lines -> one decision each."""
    return [decide(ref, index.lookup(ref), by_text[d], threshold) for ref, d in lines]


def gather(pay: bool, records: list[dict], extracted: dict, split: dict):
    from .config import Settings
    from .db import connect, verify_embeddings, verify_holdout

    settings = Settings()
    model = settings.embedding_model
    with connect(settings) as conn:
        verify_holdout(conn)
        verify_embeddings(conn)
        index, cat_rows = catalogue_index(conn)
        print(
            f"catalogue: {len(cat_rows)} rows, {len(index.by_gtin)} valid GTINs, "
            "no GTIN-14 collisions"
        )

        texts = sorted({e["designation"] for e in extracted.values()})
        missing = uncached_texts(conn, texts, model)
        print(f"query texts: {len(texts)} distinct, {len(missing)} not yet embedded")
        client = None
        if missing:
            est = estimate(missing)
            print(
                f"estimate: {est['texts']} texts, {est['requests']} requests, "
                f"<= {est['tokens_upper_bound']:,} tokens, "
                f"<= ${est['usd_upper_bound']:.5f} ({model})"
            )
            if not pay:
                print("no API calls made: run with --pay to embed them")
                return None
            # Same timeout and retries as extraction: every outside call has a
            # time limit.
            from .extract import openai_client

            client = openai_client()
        by_text = candidates_by_text(conn, texts, client, model)
        if missing:
            print(f"embedded {len(missing)} query texts")

    split_of = {tuple(k): "tuning" for k in split["tuning"]}
    split_of.update({tuple(k): "test" for k in split["test"]})
    lines = []
    for r in records:
        e = extracted[r["key"]]
        lines.append(
            Line(
                key=r["key"],
                split=split_of[r["key"]],
                mode=r["mode"],
                cls=r["cls"],
                codes=r["codes"],
                ref=e["ref"],
                designation=e["designation"],
                hit=index.lookup(e["ref"]),
                candidates=by_text[e["designation"]],
            )
        )
    return lines, index, twin_keys(cat_rows), model


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------


def r6(x):
    """Round for display only. Nothing rounded here is ever read back to make
    a decision; the stored threshold is never passed through this."""
    return None if x is None else round(x, 6)


def pct(x) -> str:
    return "—" if x is None else f"{100 * x:.1f}%"


def ci(pair) -> str:
    return "—" if pair is None else f"[{100 * pair[0]:.1f}–{100 * pair[1]:.1f}]"


def decision_row(ln: Line, d: Decision) -> dict:
    return {
        "quote_id": ln.key[0],
        "line_no": ln.key[1],
        "split": ln.split,
        "mode": ln.mode,
        "cls": ln.cls,
        "truth_codes": ln.codes,
        "ref": ln.ref,
        "designation": ln.designation,
        "route": d.route,
        "path": d.path,
        "approved_code": d.approved_code,
        "barcode_code": d.barcode_code,
        "reason": d.reason,
        "margin": r6(d.margin),
        "top3": [[c, r6(s)] for c, s in d.top3],
        "correct_auto": is_correct_auto(d, ln.cls, ln.codes),
    }


def operating_point(lines: list[Line], model: str) -> dict:
    threshold = choose(lines, OPERATING_TARGET)
    tuning = [ln for ln in lines if ln.split == "tuning"]
    stats = gate_stats(tuning, decide_all(tuning, threshold))
    return {
        "target_precision": OPERATING_TARGET,
        # The exact float select_threshold returned, never rounded: JSON
        # round-trips floats exactly, and the gate compares with >=, so a
        # line whose margin equals the threshold must still be approved.
        "threshold": threshold,
        "signal": "top1 - top2 cosine similarity (decision 011)",
        "variant": VARIANT,
        "embedding_model": model,
        "guard_k": GUARD_K,
        "chosen_on": "tuning lines, vector path only (eval/split.json)",
        "tuning": {
            "coverage": r6(stats["all"]["coverage"]),
            "precision": r6(stats["all"]["precision"]),
            "vector_coverage": r6(stats[VECTOR]["coverage"]),
            "vector_precision": r6(stats[VECTOR]["precision"]),
        },
    }


def ensure_operating_point(path: Path, computed: dict) -> tuple[dict, bool]:
    if path.exists():
        stored = json.loads(path.read_text(encoding="utf-8"))
        if stored != json.loads(dump(computed)):
            raise AssertionError(
                f"{path.name} differs from the operating point recomputed on the "
                "tuning lines; the data or the code changed"
            )
        return stored, False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump(computed), encoding="utf-8")
    return computed, True


def mode_breakdown(lines, decisions, expected: dict[str, int]) -> dict:
    out = {}
    for mode in sorted(expected):
        pairs = [
            (ln, d) for ln, d in zip(lines, decisions, strict=True) if ln.mode == mode
        ]
        if len(pairs) != expected[mode]:
            raise AssertionError(
                f"{mode}: {len(pairs)} test lines, expected {expected[mode]}"
            )
        auto = [(ln, d) for ln, d in pairs if d.route == AUTO]
        correct = sum(is_correct_auto(d, ln.cls, ln.codes) for ln, d in auto)
        out[mode] = {
            "lines": len(pairs),
            "auto": len(auto),
            "correct": correct,
            "errors": len(auto) - correct,
            "human": len(pairs) - len(auto),
        }
    return out


def test_report(lines: list[Line], threshold, expected_modes) -> dict:
    test = [ln for ln in lines if ln.split == "test"]
    decisions = decide_all(test, threshold)
    stats = gate_stats(test, decisions)
    by_cls = {}
    for cls in ("absent", "ambiguous"):
        pairs = [
            (ln, d) for ln, d in zip(test, decisions, strict=True) if ln.cls == cls
        ]
        held = sum(d.route == HUMAN for _, d in pairs)
        by_cls[cls] = {"lines": len(pairs), "not_auto_approved": held}
    reasons = Counter(d.reason for d in decisions if d.route == HUMAN)
    return {
        "lines": len(test),
        "stats": stats,
        "not_auto_approved": by_cls,
        "per_reason": {r: reasons.get(r, 0) for r in REASONS},
        "by_mode": mode_breakdown(test, decisions, expected_modes),
        "gtin14_lookups": sum(
            ln.hit is not None and ln.hit.how == "gtin14" for ln in test
        ),
    }


def results_markdown(res: dict) -> str:
    L = ["# Matching and gate results", ""]
    L += [
        (
            f"Split: {res['split']['tuning']} tuning + {res['split']['test']} test. "
            f"Variant {VARIANT}, guard top-{GUARD_K}, model {res['model']}."
        ),
        "",
        "## Trade-off (threshold chosen on tuning vector path only)",
        "",
        (
            "The description (vector) path leads: the threshold is chosen there, "
            "and synthetic barcodes cannot be wrong. Approved = approved/lines; "
            "precision with Wilson 95%."
        ),
        "",
        (
            "| Target | Threshold "
            "| Tuning vector approved | wrong | precision "
            "| Test vector approved | wrong | precision "
            "| Test all approved | wrong | precision |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    def cells(s: dict) -> str:
        return (
            f"{s['auto']}/{s['lines']} | {s['errors']} | "
            f"{pct(s['precision'])} {ci(s['precision_ci'])}"
        )

    for row in res["tradeoff"]:
        th = "none" if row["threshold"] is None else f"{row['threshold']:.4f}"
        L.append(
            f"| {row['target']:.2f} | {th} | {cells(row['tuning'][VECTOR])} | "
            f"{cells(row['test'][VECTOR])} | {cells(row['test']['all'])} |"
        )
    t = res["test_at_operating_point"]
    L += ["", f"## Test lines at the {OPERATING_TARGET:.0%} operating point", ""]
    L += ["| Path | Lines | Auto | Errors | Coverage | Precision [Wilson 95%] |"]
    L += ["|---|---|---|---|---|---|"]
    for name in ("all", BARCODE, VECTOR):
        s = t["stats"][name]
        L.append(
            f"| {name} | {s['lines']} | {s['auto']} | {s['errors']} | "
            f"{pct(s['coverage'])} | {pct(s['precision'])} {ci(s['precision_ci'])} |"
        )
    L += [""]
    for cls, v in t["not_auto_approved"].items():
        L.append(
            f"- {cls} lines not auto-approved: {v['not_auto_approved']}/{v['lines']}"
        )
    L.append(f"- lookups resolved only by GTIN-14 normalisation: {t['gtin14_lookups']}")
    L += ["", "| Reason | Lines |", "|---|---|"]
    L += [f"| {r} | {n} |" for r, n in t["per_reason"].items()]
    by_target = {row["target"]: row["test_by_mode"] for row in res["tradeoff"]}
    for target, by_mode in ((0.95, by_target[0.95]), (OPERATING_TARGET, t["by_mode"])):
        L += ["", f"Test lines by mode at the {target:.0%} target:", ""]
        L += ["| Mode | Lines | Auto | Correct | Wrong auto | To a person |"]
        L += ["|---|---|---|---|---|---|"]
        for m, v in by_mode.items():
            L.append(
                f"| {m} | {v['lines']} | {v['auto']} | {v['correct']} "
                f"| {v['errors']} | {v['human']} |"
            )
    L += ["", "## Guard test (swapped barcodes, non-twin, in memory)", ""]
    L += [
        (
            "| Split | Barcode lines | Swaps caught | Lines with every swap caught "
            "| Correct barcodes wrongly blocked |"
        ),
        "|---|---|---|---|---|",
    ]
    for split, g in res["guard_test"].items():
        L.append(
            f"| {split} | {g['barcode_lines']} | {g['swaps_caught']}/{g['swaps']} | "
            f"{g['lines_all_swaps_caught']}/{g['barcode_lines']} "
            f"{ci(g['lines_all_swaps_caught_ci'])} | "
            f"{g['correct_wrongly_blocked']}/{g['barcode_lines']} "
            f"{ci(g['correct_wrongly_blocked_ci'])} |"
        )
    L += ["", "Intervals are on lines, not swaps: each line appears in many swaps.", ""]
    ex, ar = res["extraction_cost"]["extracted"], res["extraction_cost"]["archived"]
    L += ["## What extraction cost (tuning lines, vector-only recall@1)", ""]
    L.append(f"- extracted text: {ex['recall@1']:.4f} (n = {ex['n']} scorable)")
    if ar is None:
        L.append("- archived generator text: archive not available")
    else:
        L.append(
            f"- archived generator text: {ar['recall@1']:.4f} (n = {ar['n']} scorable)"
        )
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m supplier_quote_matcher.match")
    ap.add_argument("--pay", action="store_true", help="embed missing query texts")
    args = ap.parse_args(argv)

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    records = load_records(QUOTES_DIR)
    extracted = load_extracted(EXTRACTIONS_DIR)
    if set(extracted) != {r["key"] for r in records}:
        raise AssertionError("extracted lines and record lines do not pair up")
    print(f"{len(records)} record lines, {len(extracted)} extracted lines paired")

    split, created = ensure_split(SPLIT_FILE, records, manifest, ARCHIVE_DIR)
    verb = "written (archive verified)" if created else "read"
    print(
        f"split {verb}: {len(split['tuning'])} tuning + {len(split['test'])} test "
        f"-> {SPLIT_FILE.relative_to(PROJECT_ROOT)}"
    )

    gathered = gather(args.pay, records, extracted, split)
    if gathered is None:
        sys.exit(2)
    lines, index, twins, model = gathered

    expected_test_modes = expected_by_mode(manifest)["test"]
    tradeoff = []
    for target in TARGETS:
        th = choose(lines, target)
        row = {"target": target, "threshold": th}
        for name in ("tuning", "test"):
            subset = [ln for ln in lines if ln.split == name]
            decisions = decide_all(subset, th)
            row[name] = gate_stats(subset, decisions)
            if name == "test":
                row["test_by_mode"] = mode_breakdown(
                    subset, decisions, expected_test_modes
                )
        tradeoff.append(row)

    op, op_created = ensure_operating_point(
        OPERATING_POINT_FILE, operating_point(lines, model)
    )
    print(
        f"operating point {'written' if op_created else 'read and reproduced'}: "
        f"target {op['target_precision']}, threshold {op['threshold']} "
        f"-> {OPERATING_POINT_FILE.relative_to(PROJECT_ROOT)}"
    )
    threshold = op["threshold"]

    results = {
        "model": model,
        "split": {"tuning": len(split["tuning"]), "test": len(split["test"])},
        "operating_point": op,
        "tradeoff": tradeoff,
        "test_at_operating_point": test_report(lines, threshold, expected_test_modes),
        "guard_test": guard_test(lines, index, twins),
        "extraction_cost": {
            "extracted": recall1_extracted(lines),
            "archived": recall1_archived(ARCHIVE_DIR),
        },
    }

    GATE_DIR.mkdir(parents=True, exist_ok=True)
    decisions = decide_all(lines, threshold)
    (GATE_DIR / "decisions.jsonl").write_text(
        "".join(
            json.dumps(decision_row(ln, d), sort_keys=True, ensure_ascii=False) + "\n"
            for ln, d in zip(lines, decisions, strict=True)
        ),
        encoding="utf-8",
    )
    (GATE_DIR / "results.json").write_text(dump(results), encoding="utf-8")
    md = results_markdown(results)
    (GATE_DIR / "results.md").write_text(md, encoding="utf-8")

    print()
    print(md)
    print(
        f"written: {GATE_DIR.relative_to(PROJECT_ROOT)}/decisions.jsonl, results.json, results.md"
    )


if __name__ == "__main__":
    main()
