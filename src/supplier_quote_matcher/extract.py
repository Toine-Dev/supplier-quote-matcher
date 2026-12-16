"""Extract every quote PDF into structured lines with an LLM, and score the copy.

Milestone 3. Each PDF's text layer is read with pypdf in two modes: layout
(decision 015, the main path) and plain (the naive path, on both drawing
orders). Each text goes to the chat model once. The answer is checked against
what is printed, which is printable() applied to the quote record (decision
009), never against anything this module produces.

Nothing is spent by default. Without --pay the module makes no API calls and
needs no key: it prints the cost of the calls still missing from the cache and
scores what the cache already holds.

Run:  uv run python -m supplier_quote_matcher.extract            (free)
      uv run python -m supplier_quote_matcher.extract --pay      (paid calls)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_settings import BaseSettings
from pypdf import PdfReader

from supplier_quote_matcher.config import Settings
from supplier_quote_matcher.evaluate import wilson_ci
from supplier_quote_matcher.generate import PROJECT_ROOT, Quote, QuoteLine, Rendered
from supplier_quote_matcher.render import ORDERS, layout, printable

PROMPT_VERSION = "1"
# Where main() keeps the cache for the default data directory; the API reads
# and writes the same entries.
CACHE_DIR = PROJECT_ROOT / "data" / "generated" / "extractions" / "cache"

# gpt-4.1-mini list prices, USD per token. Used for estimates and run cost only.
PRICE_IN = Decimal("0.40") / 1_000_000
PRICE_OUT = Decimal("1.60") / 1_000_000
# The run refuses to start paid calls whose upper cost bound exceeds this.
MAX_SPEND = Decimal("2.00")

# Client limits. The first full run stalled about 10 minutes on one request,
# until the library's default 10-minute timeout retried it. The largest of the
# 471 answers was 318 tokens; one that hits the cap returns
# finish_reason="length" and counts as a failed extraction. None of these is
# part of the cache key, so cached answers are unaffected.
REQUEST_TIMEOUT = 60  # seconds
MAX_RETRIES = 2
MAX_OUTPUT_TOKENS = 4000

# Audited constant, written by hand from decision 014 (seed 20261204): every
# mode of PILOT_PLAN has 100 lines. Not computed from the data it checks.
EXPECTED_LINES_PER_MODE = {
    "baseline_ref": 100,
    "baseline_name": 100,
    "name_case": 100,
    "name_deaccent": 100,
    "brand_omitted": 100,
    "ambiguous_targeted": 100,
    "absent": 100,
}

KINDS = ("layout", "plain")
TEXT_FIELDS = ("ref", "designation", "unit")
NUMBER_FIELDS = ("quantity", "unit_price", "line_total")
LINE_FIELDS = TEXT_FIELDS + NUMBER_FIELDS
HEADER_FIELDS = ("quote_number", "date", "supplier")
STRUCTURE = ("missed", "merged", "split", "extra")


# --- the wire schema ----------------------------------------------------------
#
# Rendered is the extraction target, but it cannot go on the wire as is: its
# Decimal and int fields would let the model answer with JSON numbers, which
# Python reads as floats. So the model fills an all-text schema and the code
# converts the strings. Text-field descriptions are copied from Rendered, so
# there is one source for them. Number fields get their own wording on
# purpose: Rendered's line_total says it "should equal quantity multiplied by
# unit_price", which, sent to a model, invites it to compute rather than copy.

AS_PRINTED = (
    " Copy the characters exactly as printed, as text. Never compute, round or "
    "reformat."
)


def _desc(name: str) -> str:
    return Rendered.model_fields[name].description or ""


class WireLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_no: str = Field(
        description="The line number printed in the N° column." + AS_PRINTED
    )
    ref: str = Field(description=_desc("ref"))
    designation: str = Field(
        description=_desc("designation")
        + " If it wraps onto several printed lines, join the pieces with one space."
    )
    quantity: str = Field(description="Number of units ordered." + AS_PRINTED)
    unit: str = Field(description=_desc("unit"))
    unit_price: str = Field(
        description="Price per unit, excluding VAT (HT)." + AS_PRINTED
    )
    line_total: str = Field(description="Line amount, excluding VAT (HT)." + AS_PRINTED)


class WireQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quote_number: str = Field(
        description="The quote's own number, as printed, without its label."
    )
    date: str = Field(description="The quote's date, as printed, without its label.")
    supplier: str = Field(
        description="The supplier's name (the issuer, not the client), as printed."
    )
    lines: list[WireLine] = Field(description="Every line of the table, in order.")


SCHEMA = WireQuote.model_json_schema()

SYSTEM_PROMPT = """\
You read the text layer of one supplier quote (devis), extracted from a PDF, \
and return its header fields and every line of its table.

Rules:
- Copy every value exactly as printed: same case, same accents, same spelling, \
same punctuation, same spacing between words. Do not correct, translate, \
normalise, complete or shorten anything.
- A description that wraps onto several printed lines is one value: join its \
pieces, in reading order, with one space.
- Line numbers, quantities, prices, amounts and dates: copy the characters as \
printed. Do not compute, round or reformat.
- If a line cites no reference, ref is the empty string.
- Column headings and totals are not lines."""


# --- the product: Rendered, plus the printed N° -------------------------------


class ExtractedLine(BaseModel):
    """One extracted line: the printed N° and the milestone-1a contract."""

    line_no: int
    rendered: Rendered


class ExtractedQuote(BaseModel):
    quote_number: str
    date: str
    supplier: str
    lines: list[ExtractedLine]
    unconvertible: list[WireLine] = Field(
        default_factory=list,
        description="Lines whose N° or numbers were not plain ASCII numbers.",
    )


# Plain ASCII digits only. `\d` and Decimal() both accept full-width and other
# Unicode digits, and Decimal() also accepts "1_000", "NaN" and "Infinity".
_INT = re.compile(r"[0-9]+")
_DEC = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")


def parse_int(text: str) -> int | None:
    t = text.strip()
    return int(t) if _INT.fullmatch(t) else None


def parse_decimal(text: str) -> Decimal | None:
    t = text.strip()
    return Decimal(t) if _DEC.fullmatch(t) else None


def to_rendered(w: WireLine) -> ExtractedLine | None:
    """Convert one wire line, or None if any number fails to parse."""
    n, q = parse_int(w.line_no), parse_int(w.quantity)
    pu, total = parse_decimal(w.unit_price), parse_decimal(w.line_total)
    if n is None or q is None or pu is None or total is None:
        return None
    return ExtractedLine(
        line_no=n,
        rendered=Rendered(
            ref=w.ref.strip(),
            designation=w.designation.strip(),
            quantity=q,
            unit=w.unit.strip(),
            unit_price=pu,
            line_total=total,
        ),
    )


def to_extracted(wire: WireQuote) -> ExtractedQuote:
    lines, bad = [], []
    for w in wire.lines:
        e = to_rendered(w)
        if e is None:
            bad.append(w)
        else:
            lines.append(e)
    return ExtractedQuote(
        quote_number=wire.quote_number.strip(),
        date=wire.date.strip(),
        supplier=wire.supplier.strip(),
        lines=lines,
        unconvertible=bad,
    )


# --- the response cache --------------------------------------------------------


class StaleCacheError(Exception):
    """A cache entry does not belong to the current prompt, schema or input."""


def prompt_fingerprint() -> str:
    blob = json.dumps([SYSTEM_PROMPT, SCHEMA], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def cache_key(model: str, text: str) -> str:
    # A serialised list, not concatenation: ("ab", "c") and ("a", "bc") differ.
    blob = json.dumps([model, PROMPT_VERSION, text], ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


class Cache:
    """One JSON file per model response, keyed by the exact input."""

    def __init__(self, directory: Path):
        self.dir = directory

    def _path(self, model: str, text: str) -> Path:
        return self.dir / f"{cache_key(model, text)}.json"

    def has(self, model: str, text: str) -> bool:
        return self._path(model, text).exists()

    def get(self, model: str, text: str) -> dict[str, Any] | None:
        path = self._path(model, text)
        if not path.exists():
            return None
        entry = json.loads(path.read_text(encoding="utf-8"))
        if (
            entry["input_text"] != text
            or entry["model"] != model
            or entry["prompt_version"] != PROMPT_VERSION
        ):
            raise StaleCacheError(f"{path.name}: entry does not match its key")
        if entry["prompt_fingerprint"] != prompt_fingerprint():
            raise StaleCacheError(
                f"{path.name}: the prompt or schema changed since this answer was "
                f"cached; bump PROMPT_VERSION (now {PROMPT_VERSION!r})"
            )
        return entry

    def put(self, model: str, text: str, response: dict[str, Any]) -> dict[str, Any]:
        self.dir.mkdir(parents=True, exist_ok=True)
        entry = {
            "model": model,
            "prompt_version": PROMPT_VERSION,
            "prompt_fingerprint": prompt_fingerprint(),
            "input_text": text,
            **response,
        }
        path = self._path(model, text)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(entry, indent=1, ensure_ascii=False), encoding="utf-8"
        )
        tmp.replace(path)  # atomic: a crash never leaves half an entry
        return entry


def call_model(client: Any, model: str, text: str) -> dict[str, Any]:
    """One chat call. API errors propagate: they are not responses, not cached."""
    resp = client.chat.completions.create(
        model=model,
        temperature=0,
        max_tokens=MAX_OUTPUT_TOKENS,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"<document>\n{text}\n</document>"},
        ],
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "quote", "strict": True, "schema": SCHEMA},
        },
    )
    choice = resp.choices[0]
    return {
        "response_model": resp.model,
        "content": choice.message.content,
        "refusal": getattr(choice.message, "refusal", None),
        "finish_reason": choice.finish_reason,
        "usage": {
            "prompt_tokens": resp.usage.prompt_tokens,
            "completion_tokens": resp.usage.completion_tokens,
        },
    }


def validate(entry: dict[str, Any]) -> tuple[WireQuote | None, str | None]:
    """The parsed answer, or the reason it counts as a failed extraction."""
    if entry.get("refusal"):
        return None, f"refusal: {entry['refusal']!r}"
    if entry.get("finish_reason") != "stop":
        return None, f"finish_reason={entry.get('finish_reason')!r}"
    try:
        return WireQuote.model_validate_json(entry.get("content") or ""), None
    except ValidationError as e:
        first = e.errors()[0]
        return None, f"invalid response ({e.error_count()} errors): {first['msg']}"


# --- scoring --------------------------------------------------------------------


def _words_in(haystack: str, needle: str) -> bool:
    """`needle` occurs in `haystack` as whole words."""
    return f" {needle} " in f" {haystack} "


def text_ok(expected: str, extracted: str) -> bool:
    """Exact match against the printed text. Only the extracted side is
    stripped; no case or accent folding, which would hide the errors we test."""
    return extracted.strip() == printable(expected)


def line_field_ok(ql: QuoteLine, w: WireLine, name: str) -> bool:
    r = ql.rendered
    if name in TEXT_FIELDS:
        return text_ok(getattr(r, name), getattr(w, name))
    if name == "quantity":
        q = parse_int(w.quantity)
        return q is not None and Decimal(q) == Decimal(r.quantity)
    value = parse_decimal(getattr(w, name))
    return value is not None and value == getattr(r, name)


def expected_value(ql: QuoteLine, name: str) -> str:
    v = getattr(ql.rendered, name)
    return printable(v) if name in TEXT_FIELDS else str(v)


@dataclass
class Pairing:
    paired: dict[int, int]  # expected line_no -> extracted index
    split: dict[int, int]  # extracted index -> expected line_no it is a piece of
    merged: dict[int, int]  # expected line_no -> extracted index that swallowed it
    missed: list[int]  # expected line_no
    extra: list[int]  # extracted index


def pair_lines(expected: list[QuoteLine], got: list[WireLine]) -> Pairing:
    """Pair lines by printed N°, then explain what is left over.

    An extracted line with no N°, an N° the quote does not have, or an N°
    already taken is unpaired. An unpaired piece of a paired line's
    designation is a split; an unpaired expected line whose designation sits
    inside another extracted line's is merged; the rest is missed or extra.
    """
    by_no = {ql.line_no: ql for ql in expected}
    paired: dict[int, int] = {}
    unpaired: list[int] = []
    for i, w in enumerate(got):
        n = parse_int(w.line_no)
        if n in by_no and n not in paired:
            paired[n] = i
        else:
            unpaired.append(i)

    split: dict[int, int] = {}
    for i in unpaired:
        piece = got[i].designation.strip()
        if not piece:
            continue
        for n, j in paired.items():
            full = printable(by_no[n].rendered.designation)
            if got[j].designation.strip() != full and _words_in(full, piece):
                split[i] = n
                break

    merged: dict[int, int] = {}
    for ql in expected:
        if ql.line_no in paired:
            continue
        full = printable(ql.rendered.designation)
        for i, w in enumerate(got):
            d = w.designation.strip()
            if i not in split and d != full and _words_in(d, full):
                merged[ql.line_no] = i
                break

    missed = [n for n in by_no if n not in paired and n not in merged]
    hosts = set(merged.values())
    extra = [i for i in unpaired if i not in split and i not in hosts]
    return Pairing(paired, split, merged, missed, extra)


@dataclass
class LineScore:
    quote_id: str
    line_no: int
    mode: str
    wrapped: bool
    status: str  # paired | missed | merged | failed
    correct: dict[str, bool]

    @property
    def all_correct(self) -> bool:
        return all(self.correct.values())


@dataclass
class Mismatch:
    quote_id: str
    line_no: int | None
    field: str
    expected: str
    extracted: str


@dataclass
class DocScore:
    quote_id: str
    failure: str | None
    header: dict[str, bool]
    lines: list[LineScore]
    counts: dict[str, int]  # missed, merged, split, extra
    mismatches: list[Mismatch] = field(default_factory=list)
    # Diagnostic only, feeds no score: paired lines whose wrong designation is
    # exactly another expected line's designation in the same document.
    shifted: int = 0


def mode_of(ql: QuoteLine) -> str:
    """The generator mode stored with the line. build_lines() writes
    truth.corruptions as [mode.name, *spec.corruptions]; evaluate.load_lines
    reads the mode from the same place."""
    return ql.truth.corruptions[0]


def score_document(
    quote: Quote,
    wire: WireQuote | None,
    failure: str | None,
    wrapped: dict[int, bool],
) -> DocScore:
    qid = quote.quote_id

    def blank(status: str) -> list[LineScore]:
        return [
            LineScore(
                qid,
                ql.line_no,
                mode_of(ql),
                wrapped[ql.line_no],
                status,
                dict.fromkeys(LINE_FIELDS, False),
            )
            for ql in quote.lines
        ]

    if wire is None:
        return DocScore(
            qid,
            failure,
            dict.fromkeys(HEADER_FIELDS, False),
            blank("failed"),
            dict.fromkeys(STRUCTURE, 0),
            [Mismatch(qid, None, "document", "a valid extraction", failure or "")],
        )

    mismatches: list[Mismatch] = []
    expected_header = {
        "quote_number": quote.quote_id,
        "date": quote.issue_date,
        "supplier": quote.supplier,
    }
    header = {}
    for name, exp in expected_header.items():
        got = getattr(wire, name)
        header[name] = text_ok(exp, got)
        if not header[name]:
            mismatches.append(Mismatch(qid, None, name, printable(exp), got))

    p = pair_lines(quote.lines, wire.lines)
    lines: list[LineScore] = []
    shifted = 0
    for ql in quote.lines:
        n = ql.line_no
        if n in p.paired:
            w = wire.lines[p.paired[n]]
            correct = {f: line_field_ok(ql, w, f) for f in LINE_FIELDS}
            others = {
                printable(o.rendered.designation) for o in quote.lines if o.line_no != n
            }
            if not correct["designation"] and w.designation.strip() in others:
                shifted += 1
            for f, ok in correct.items():
                if not ok:
                    mismatches.append(
                        Mismatch(qid, n, f, expected_value(ql, f), getattr(w, f))
                    )
            status = "paired"
        else:
            correct = dict.fromkeys(LINE_FIELDS, False)
            if n in p.merged:
                status = "merged"
                host = wire.lines[p.merged[n]]
                got = f"<merged into N° {host.line_no!r}: {host.designation!r}>"
            else:
                status = "missed"
                got = "<missed>"
            mismatches.append(
                Mismatch(qid, n, "line", printable(ql.rendered.designation), got)
            )
        lines.append(LineScore(qid, n, mode_of(ql), wrapped[n], status, correct))

    for i in p.extra:
        w = wire.lines[i]
        mismatches.append(
            Mismatch(
                qid,
                None,
                "extra line",
                "<none>",
                f"N° {w.line_no!r}: {w.designation!r}",
            )
        )
    for i, n in p.split.items():
        w = wire.lines[i]
        mismatches.append(
            Mismatch(
                qid, n, "split piece", "<none>", f"N° {w.line_no!r}: {w.designation!r}"
            )
        )

    counts = {
        "missed": len(p.missed),
        "merged": len(p.merged),
        "split": len(p.split),
        "extra": len(p.extra),
    }
    return DocScore(qid, None, header, lines, counts, mismatches, shifted)


def rate(k: int, n: int) -> dict[str, Any]:
    lo, hi = wilson_ci(k, n)
    return {
        "k": k,
        "n": n,
        "p": round(k / n, 4) if n else None,
        "lo": round(lo, 4) if n else None,
        "hi": round(hi, 4) if n else None,
    }


def summarise(docs: list[DocScore]) -> dict[str, Any]:
    lines = [ls for d in docs for ls in d.lines]
    n = len(lines)
    return {
        "documents": len(docs),
        "failed_documents": sum(d.failure is not None for d in docs),
        "lines": n,
        "fields": {f: rate(sum(ls.correct[f] for ls in lines), n) for f in LINE_FIELDS},
        "all_fields": rate(sum(ls.all_correct for ls in lines), n),
        "header": {
            f: rate(sum(d.header[f] for d in docs), len(docs)) for f in HEADER_FIELDS
        },
        "structure": {
            k: {
                "lines": sum(d.counts[k] for d in docs),
                "documents": sum(d.counts[k] > 0 for d in docs),
            }
            for k in STRUCTURE
        },
        "shifted": {
            "lines": sum(d.shifted for d in docs),
            "documents": sum(d.shifted > 0 for d in docs),
        },
        "documents_structure_clean": rate(
            sum(d.failure is None and not any(d.counts.values()) for d in docs),
            len(docs),
        ),
    }


def breakdown(docs: list[DocScore], key: str) -> dict[str, Any]:
    groups: dict[str, list[LineScore]] = {}
    for ls in (ls for d in docs for ls in d.lines):
        groups.setdefault(str(getattr(ls, key)), []).append(ls)
    return {
        g: {
            "lines": len(ls),
            "fields": {
                f: rate(sum(x.correct[f] for x in ls), len(ls)) for f in LINE_FIELDS
            },
            "all_fields": rate(sum(x.all_correct for x in ls), len(ls)),
        }
        for g, ls in sorted(groups.items())
    }


def check_modes(quotes: list[Quote], expected: dict[str, int]) -> None:
    counts = Counter(mode_of(ql) for q in quotes for ql in q.lines)
    if dict(counts) != expected:
        raise ValueError(
            f"mode breakdown {dict(sorted(counts.items()))} does not match the "
            f"audited plan {expected}"
        )


# --- running ----------------------------------------------------------------------


@dataclass(frozen=True)
class Job:
    kind: str  # layout | plain
    order: str  # rows | columns
    quote_id: str
    text: str


def layout_text(page: Any) -> str:
    """The extraction input (decision 015). The only place layout mode is read."""
    return page.extract_text(extraction_mode="layout")


def read_texts(pdf: Path) -> dict[str, str]:
    page = PdfReader(pdf).pages[0]
    return {
        "layout": layout_text(page),
        "plain": page.extract_text(),
    }


def unique_missing(jobs: list[Job], cache: Cache, model: str) -> list[str]:
    seen: dict[str, None] = {}
    for j in jobs:
        if j.text not in seen and not cache.has(model, j.text):
            seen[j.text] = None
    return list(seen)


def prompt_overhead_chars() -> int:
    """Characters sent with every document: system prompt, schema, wrapper."""
    return len(SYSTEM_PROMPT) + len(json.dumps(SCHEMA, ensure_ascii=False)) + 60


def estimate_upper(text: str) -> dict[str, Any]:
    """Cost bound for one document with no answer key to size the output.

    Input uses the pessimistic chars/2.5 ratio of estimate(); output is the
    hard cap MAX_OUTPUT_TOKENS, which the API cannot exceed.
    """
    tokens_in = (len(text) + prompt_overhead_chars()) * 2 // 5
    return {
        "calls": 1,
        "input_tokens_upper_bound": tokens_in,
        "output_tokens_upper_bound": MAX_OUTPUT_TOKENS,
        "usd_upper_bound": tokens_in * PRICE_IN + MAX_OUTPUT_TOKENS * PRICE_OUT,
    }


def estimate(texts: list[str], quotes_by_text: dict[str, Quote]) -> dict[str, Any]:
    """Token and cost bounds for `texts`, from character counts (no tokenizer).
    chars/4 is the usual average; chars/2.5 is a pessimistic bound for text
    with many spaces and digits."""
    overhead = prompt_overhead_chars()
    in_chars = sum(len(t) + overhead for t in texts)
    out_chars = 0
    for t in texts:
        q = quotes_by_text[t]
        out_chars += len(
            json.dumps(
                {
                    "quote_number": q.quote_id,
                    "date": q.issue_date,
                    "supplier": q.supplier,
                    "lines": [
                        {
                            "line_no": str(ql.line_no),
                            **ql.rendered.model_dump(mode="json"),
                        }
                        for ql in q.lines
                    ],
                },
                ensure_ascii=False,
            )
        )
    low = {"in": in_chars // 4, "out": out_chars // 4}
    high = {"in": in_chars * 2 // 5, "out": out_chars * 2 // 5}

    def cost(t: dict[str, int]) -> Decimal:
        return t["in"] * PRICE_IN + t["out"] * PRICE_OUT

    return {
        "calls": len(texts),
        "low": low,
        "high": high,
        "cost_low": cost(low),
        "cost_high": cost(high),
    }


def fetch(texts: list[str], cache: Cache, model: str, client: Any) -> dict[str, int]:
    used = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    for i, text in enumerate(texts, start=1):
        entry = cache.put(model, text, call_model(client, model, text))
        used["calls"] += 1
        used["prompt_tokens"] += entry["usage"]["prompt_tokens"]
        used["completion_tokens"] += entry["usage"]["completion_tokens"]
        if i % 25 == 0 or i == len(texts):
            print(f"  called {i}/{len(texts)}")
    return used


def openai_client() -> Any:
    from openai import OpenAI

    return OpenAI(
        api_key=Settings().openai_api_key.get_secret_value(),
        timeout=REQUEST_TIMEOUT,
        max_retries=MAX_RETRIES,
    )


def spend(
    missing: list[str],
    cache: Cache,
    model: str,
    pay: bool,
    est: dict[str, Any],
    make_client: Callable[[], Any],
) -> dict[str, int]:
    """The only place money is spent: never without `pay`, never over MAX_SPEND.
    The client is built only once both checks pass."""
    if not missing:
        return {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    if not pay:
        print(f"no API calls made: {len(missing)} texts not extracted (run with --pay)")
        return {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    if est["cost_high"] > MAX_SPEND:
        raise SystemExit(
            f"refused: upper cost bound ${est['cost_high']:.2f} exceeds "
            f"MAX_SPEND ${MAX_SPEND}"
        )
    return fetch(missing, cache, model, make_client())


class PaidCallRefused(Exception):
    """A document needs a paid call that is not allowed. Nothing was called."""

    def __init__(self, reason: str, estimate: dict[str, Any]):
        super().__init__(reason)
        self.reason = reason
        self.estimate = estimate


class ExtractionFailed(Exception):
    """The model answered, but the answer is not a usable extraction."""


def extract_document(
    text: str,
    cache: Cache,
    model: str,
    allow_paid: bool,
    make_client: Callable[[], Any],
) -> tuple[ExtractedQuote, bool]:
    """One document's layout text -> (extraction, came from the cache).

    Same cache, prompt and client limits as the batch run. A cache miss is
    called only when `allow_paid` and the bound is within MAX_SPEND; the
    client is built only after both checks pass. The answer is cached
    before validation, exactly as fetch() does.
    """
    entry = cache.get(model, text)
    from_cache = entry is not None
    if entry is None:
        est = estimate_upper(text)
        if not allow_paid:
            raise PaidCallRefused("extraction not cached; paid calls are off", est)
        if est["usd_upper_bound"] > MAX_SPEND:
            raise PaidCallRefused(
                f"upper cost bound exceeds MAX_SPEND ${MAX_SPEND}", est
            )
        entry = cache.put(model, text, call_model(make_client(), model, text))
    wire, failure = validate(entry)
    if failure:
        raise ExtractionFailed(failure)
    return to_extracted(wire), from_cache


def chat_model_name() -> str:
    """The chat model from settings, read without requiring the API key, so
    the free run works from a fresh clone. Same env file and default as
    config.Settings, so paid and free runs compute the same cache keys."""

    class _ModelOnly(BaseSettings):
        model_config = Settings.model_config
        chat_model: str = Settings.model_fields["chat_model"].default

    name = _ModelOnly().chat_model
    provider, _, model = name.partition(":")
    if not model:
        return provider
    if provider != "openai":
        raise SystemExit(f"chat_model {name!r}: only openai models are supported")
    return model


def fmt(r: dict[str, Any]) -> str:
    if not r["n"]:
        return "n/a"
    return f"{100 * r['p']:.1f}% [{100 * r['lo']:.1f}–{100 * r['hi']:.1f}]"


FIELD_LABELS = {
    "ref": "Réf.",
    "designation": "Désignation",
    "unit": "Unité",
    "quantity": "Qté",
    "unit_price": "PU HT",
    "line_total": "Montant HT",
}


def results_markdown(results: dict[str, Any], mismatches: list[Mismatch]) -> str:
    out = ["# Extraction results", ""]
    snaps = results["model_snapshots"]
    out.append(
        f"Model: `{results['model']}`, prompt version {results['prompt_version']}. "
        "Snapshots reported by the API (distinct responses): "
        + ", ".join(f"`{s}` ×{c}" for s, c in snaps.items())
    )
    if len(snaps) > 1:
        out.append("")
        out.append("**Warning: the cache holds answers from more than one snapshot.**")
    out += [
        "",
        (
            "Accuracy per line field; denominator = every expected line (missed, "
            "merged and failed-document lines count as wrong). Wilson 95% intervals; "
            "lines in one document are not independent, so intervals are slightly "
            "optimistic. Values shifted between lines show up as field errors; the "
            "structure columns count only lines that lost or gained an N°. "
            "Shifted (diagnostic, changes no score): designations that exactly match "
            "a different expected line's designation in the same document."
        ),
        "",
    ]
    head = ["Source", "Docs (failed)", "Lines"] + [FIELD_LABELS[f] for f in LINE_FIELDS]
    head += ["All fields", "Shifted (lines / docs)"]
    out.append("| " + " | ".join(head) + " |")
    out.append("|" + "---|" * len(head))
    for name, s in results["sources"].items():
        row = [name, f"{s['documents']} ({s['failed_documents']})", str(s["lines"])]
        row += [fmt(s["fields"][f]) for f in LINE_FIELDS] + [fmt(s["all_fields"])]
        row.append(f"{s['shifted']['lines']} / {s['shifted']['documents']}")
        out.append("| " + " | ".join(row) + " |")

    out += ["", "## Header fields and document structure", ""]
    head = ["Source", "N° de devis", "Date", "Supplier"]
    head += [f"{k} (lines / docs)" for k in STRUCTURE] + ["Docs structurally clean"]
    out.append("| " + " | ".join(head) + " |")
    out.append("|" + "---|" * len(head))
    for name, s in results["sources"].items():
        row = [name] + [fmt(s["header"][f]) for f in HEADER_FIELDS]
        row += [
            f"{s['structure'][k]['lines']} / {s['structure'][k]['documents']}"
            for k in STRUCTURE
        ]
        row.append(fmt(s["documents_structure_clean"]))
        out.append("| " + " | ".join(row) + " |")

    for title, key in (
        ("generator mode", "by_mode"),
        ("wrapped designation", "by_wrapped"),
    ):
        out += ["", f"## Layout mode, by {title}", ""]
        head = (
            ["Group", "Lines"] + [FIELD_LABELS[f] for f in LINE_FIELDS] + ["All fields"]
        )
        out.append("| " + " | ".join(head) + " |")
        out.append("|" + "---|" * len(head))
        for g, b in results["layout_breakdowns"][key].items():
            row = [g, str(b["lines"])] + [fmt(b["fields"][f]) for f in LINE_FIELDS]
            row.append(fmt(b["all_fields"]))
            out.append("| " + " | ".join(row) + " |")

    out += ["", f"## Layout-mode mismatches ({len(mismatches)})", ""]
    if mismatches:
        out.append("| Quote | N° | Field | Expected | Extracted |")
        out.append("|---|---|---|---|---|")
        for m in mismatches:
            cells = [
                m.quote_id,
                str(m.line_no or ""),
                m.field,
                repr(m.expected),
                repr(m.extracted),
            ]
            out.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None, datadir: Path | None = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m supplier_quote_matcher.extract")
    ap.add_argument("--pay", action="store_true", help="make the paid API calls")
    ap.add_argument("--limit", type=int, help="only the first N quotes")
    args = ap.parse_args(argv)

    datadir = datadir or PROJECT_ROOT / "data" / "generated"
    outdir = datadir / "extractions"
    cache = Cache(outdir / "cache")
    model = chat_model_name()

    manifest = json.loads((datadir / "manifest.json").read_text(encoding="utf-8"))
    files = sorted((datadir / "quotes").glob("*.json"))
    quotes = [Quote.model_validate_json(f.read_text(encoding="utf-8")) for f in files]
    lines_n = sum(len(q.lines) for q in quotes)
    print(
        f"quotes read: {len(quotes)} (manifest {manifest['quotes']}), "
        f"lines: {lines_n} (manifest {manifest['lines']})"
    )
    if len(quotes) != manifest["quotes"] or lines_n != manifest["lines"]:
        raise SystemExit("quote or line count differs from the manifest")
    try:
        check_modes(quotes, EXPECTED_LINES_PER_MODE)
    except ValueError as e:
        raise SystemExit(f"FAILED: {e}") from None
    print("mode check: 7 modes x 100 lines, as in decision 014")

    limited = args.limit is not None
    if limited:
        quotes = quotes[: args.limit]
        print(f"LIMITED RUN: first {len(quotes)} quotes; results files not written")

    pdfdir = datadir / "pdfs"
    jobs: list[Job] = []
    quote_of: dict[str, Quote] = {}
    for q in quotes:
        for order in ORDERS:
            pdf = pdfdir / f"{q.quote_id}.{order}.pdf"
            if not pdf.exists():
                raise SystemExit(f"missing PDF: {pdf}")
            for kind, text in read_texts(pdf).items():
                jobs.append(Job(kind, order, q.quote_id, text))
                quote_of[text] = q
    print(f"PDFs read: {len(jobs) // 2} (2 text modes each -> {len(jobs)} texts)")

    missing = unique_missing(jobs, cache, model)
    distinct = len({j.text for j in jobs})
    print(f"model: {model}  prompt version: {PROMPT_VERSION}")
    print(
        f"distinct texts: {distinct}  cached: {distinct - len(missing)}  "
        f"to call: {len(missing)}"
    )
    est = estimate(missing, quote_of)
    if missing:
        print(
            f"estimate for {est['calls']} calls: input {est['low']['in']:,}–"
            f"{est['high']['in']:,} tokens, output {est['low']['out']:,}–"
            f"{est['high']['out']:,} tokens, ${est['cost_low']:.3f}–${est['cost_high']:.3f}"
        )

    used = spend(missing, cache, model, args.pay, est, openai_client)
    spent = used["prompt_tokens"] * PRICE_IN + used["completion_tokens"] * PRICE_OUT
    print(
        f"this run: {used['calls']} API calls, {used['prompt_tokens']:,} input + "
        f"{used['completion_tokens']:,} output tokens, ${spent:.4f}"
    )

    # Score every job from the cache.
    wrapped = {
        q.quote_id: {n: len(f) > 1 for n, f in layout(q).fragments.items()}
        for q in quotes
    }
    by_id = {q.quote_id: q for q in quotes}
    scores: dict[tuple[str, str], list[DocScore]] = {}
    not_extracted: Counter[tuple[str, str]] = Counter()
    snapshots: Counter[str] = Counter()
    failures: list[str] = []
    seen_keys: set[str] = set()
    for j in jobs:
        q = by_id[j.quote_id]
        entry = cache.get(model, j.text)
        if entry is None:
            not_extracted[(j.kind, j.order)] += 1
            continue
        key = cache_key(model, j.text)
        if key not in seen_keys:
            seen_keys.add(key)
            snapshots[entry["response_model"]] += 1
        wire, failure = validate(entry)
        if failure:
            failures.append(f"{j.kind}/{j.quote_id}.{j.order}: {failure}")
        doc = score_document(q, wire, failure, wrapped[q.quote_id])
        scores.setdefault((j.kind, j.order), []).append(doc)
        record = {
            "quote_id": j.quote_id,
            "order": j.order,
            "kind": j.kind,
            "cache_key": key,
            "response_model": entry["response_model"],
            "failure": failure,
            "extracted": None
            if wire is None
            else to_extracted(wire).model_dump(mode="json"),
            "raw": None if wire is None else wire.model_dump(mode="json"),
        }
        d = outdir / j.kind
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{j.quote_id}.{j.order}.json").write_text(
            json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8"
        )

    print(f"failed extractions (counted, not skipped): {len(failures)}")
    for f in failures:
        print("  FAIL", f)
    if not_extracted:
        for (kind, order), k in sorted(not_extracted.items()):
            print(f"  {kind}-{order}: {k} documents not extracted (run with --pay)")
        print("no scores shown: some documents are not extracted yet")
        return

    # Layout: both orders give the same text, so the same cache entry. Count
    # each document once; counting both would duplicate data and narrow the
    # intervals. If any pair differs, report the two orders separately.
    layout_same = sum(
        a.text == b.text
        for a, b in zip(
            (j for j in jobs if j.kind == "layout" and j.order == "rows"),
            (j for j in jobs if j.kind == "layout" and j.order == "columns"),
            strict=True,
        )
    )
    print(f"layout text identical in both orders: {layout_same} / {len(quotes)}")
    sources: dict[str, list[DocScore]] = {}
    if layout_same == len(quotes):
        sources["layout"] = scores[("layout", "rows")]
    else:
        sources["layout-rows"] = scores[("layout", "rows")]
        sources["layout-columns"] = scores[("layout", "columns")]
    sources["plain-rows"] = scores[("plain", "rows")]
    sources["plain-columns"] = scores[("plain", "columns")]

    main_docs = next(v for k, v in sources.items() if k.startswith("layout"))
    by_mode = breakdown(main_docs, "mode")
    sizes = {g: b["lines"] for g, b in by_mode.items()}
    if not limited and sizes != EXPECTED_LINES_PER_MODE:
        raise SystemExit(f"FAILED: layout breakdown is not 7 x 100 lines: {sizes}")
    layout_mismatches = sorted(
        (m for d in main_docs for m in d.mismatches),
        key=lambda m: (m.quote_id, m.line_no or 0, m.field),
    )
    results = {
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "model_snapshots": dict(sorted(snapshots.items())),
        "layout_identical_pairs": layout_same,
        "sources": {name: summarise(docs) for name, docs in sources.items()},
        "layout_breakdowns": {
            "by_mode": by_mode,
            "by_wrapped": {
                ("wrapped" if g == "True" else "unwrapped"): b
                for g, b in breakdown(main_docs, "wrapped").items()
            },
        },
        "layout_mismatches": [m.__dict__ for m in layout_mismatches],
    }
    md = results_markdown(results, layout_mismatches)
    print()
    print(md.split("\n## Layout-mode mismatches")[0])
    print(f"layout-mode mismatches: {len(layout_mismatches)} (first 30):")
    for m in layout_mismatches[:30]:
        print(
            f"  {m.quote_id} N° {m.line_no or '-'} {m.field}: "
            f"expected {m.expected!r} got {m.extracted!r}"
        )

    if limited:
        print("LIMITED RUN: results.json and results.md not written")
        return
    blob = json.dumps(results, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    path = outdir / "results.json"
    before = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
    after = hashlib.sha256(blob.encode()).hexdigest()
    path.write_text(blob, encoding="utf-8")
    (outdir / "results.md").write_text(md, encoding="utf-8")
    verdict = (
        "first write"
        if before is None
        else (
            "identical to previous run"
            if before == after
            else "CHANGED since previous run"
        )
    )
    print(f"results.json sha256 {after[:16]}: {verdict} -> {outdir}")


if __name__ == "__main__":
    main()
