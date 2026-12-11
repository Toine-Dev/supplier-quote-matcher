"""Tests for extraction scoring, number parsing, the cache and the spend gate.

No test calls the API: a fake client stands in. Quotes are made up here, and
every expected value is written by hand, never taken from extract.py's output.
"""

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from supplier_quote_matcher import extract
from supplier_quote_matcher.extract import (
    Cache,
    StaleCacheError,
    WireLine,
    WireQuote,
    cache_key,
    check_modes,
    pair_lines,
    parse_decimal,
    parse_int,
    score_document,
    spend,
    summarise,
    unique_missing,
    validate,
)
from supplier_quote_matcher.generate import Quote, QuoteLine, Rendered, Truth


def make_quote(designations, mode="baseline_name"):
    lines = [
        QuoteLine(
            line_no=i,
            rendered=Rendered(
                ref="",
                designation=d,
                quantity=12,
                unit="carton",
                unit_price=Decimal("3.45"),
                line_total=Decimal("41.40"),
            ),
            truth=Truth(
                cls="unique",
                codes=["0001"],
                corruptions=[mode, "ref_absent", "name_exact"],
                source_code="0001",
            ),
        )
        for i, d in enumerate(designations, start=1)
    ]
    return Quote(
        quote_id="Q-TEST-0001",
        supplier="Établissements Test",
        issue_date="2026-12-10",
        total_ht=Decimal("82.80"),
        lines=lines,
    )


def wline(no, designation, **kw):
    values = {
        "line_no": str(no),
        "ref": "",
        "designation": designation,
        "quantity": "12",
        "unit": "carton",
        "unit_price": "3.45",
        "line_total": "41.40",
    }
    values.update(kw)
    return WireLine(**values)


def wquote(lines, **kw):
    values = {
        "quote_number": "Q-TEST-0001",
        "date": "2026-12-10",
        "supplier": "Établissements Test",
        "lines": lines,
    }
    values.update(kw)
    return WireQuote(**values)


def score(quote, wire, failure=None):
    wrapped = {ql.line_no: False for ql in quote.lines}
    return score_document(quote, wire, failure, wrapped)


# --- criterion 6: the comparison can fail -----------------------------------------


def test_correct_copy_scores_all_fields():
    """Control for the tests below: without it they could pass vacuously."""
    q = make_quote(["Compote de pommes"])
    doc = score(q, wquote([wline(1, "Compote de pommes")]))
    assert doc.lines[0].all_correct
    assert all(doc.header.values())
    assert doc.mismatches == []


def test_one_case_changed_word_is_an_error():
    q = make_quote(["Compote de pommes"])
    doc = score(q, wquote([wline(1, "Compote De pommes")]))
    assert doc.lines[0].correct["designation"] is False
    assert not doc.lines[0].all_correct
    assert [(m.field, m.expected, m.extracted) for m in doc.mismatches] == [
        ("designation", "Compote de pommes", "Compote De pommes")
    ]
    s = summarise([doc])
    assert (s["fields"]["designation"]["k"], s["fields"]["designation"]["n"]) == (0, 1)
    assert s["all_fields"]["k"] == 0


def test_dropped_accent_is_an_error():
    q = make_quote(["Crème brûlée"])
    assert not score(q, wquote([wline(1, "Creme brûlée")])).lines[0].all_correct


def test_supplier_accent_is_an_error():
    q = make_quote(["Compote"])
    doc = score(q, wquote([wline(1, "Compote")], supplier="Etablissements Test"))
    assert doc.header["supplier"] is False


def test_inner_double_space_is_an_error_but_outer_space_is_stripped():
    q = make_quote(["Compote de pommes"])
    assert not score(q, wquote([wline(1, "Compote  de pommes")])).lines[0].all_correct
    assert score(q, wquote([wline(1, " Compote de pommes ")])).lines[0].all_correct


def test_expected_side_goes_through_printable():
    """The record keeps a double space; the page prints one. Copying the page
    is correct."""
    q = make_quote(["Brownie  par 8"])
    assert score(q, wquote([wline(1, "Brownie par 8")])).lines[0].all_correct


def test_numbers_compare_as_decimal():
    q = make_quote(["Compote"])
    assert (
        score(q, wquote([wline(1, "Compote", line_total="41.4")])).lines[0].all_correct
    )
    doc = score(q, wquote([wline(1, "Compote", line_total="41,40")]))
    assert doc.lines[0].correct["line_total"] is False


# --- number parsing ----------------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["1,50", "1_000", "NaN", "Infinity", " ", "", "12.5.0", "１２", "1e3"]
)
def test_parse_decimal_rejects(text):
    assert parse_decimal(text) is None


@pytest.mark.parametrize("text", ["12.5", "1_2", "１２", "+3", "", "NaN"])
def test_parse_int_rejects(text):
    assert parse_int(text) is None


def test_parse_accepts_plain_numbers():
    assert parse_decimal(" 12.50 ") == Decimal("12.50")
    assert str(parse_decimal(" 12.50 ")) == "12.50"
    assert parse_decimal("-0.47") == Decimal("-0.47")
    assert parse_int(" 36 ") == 36


# --- pairing --------------------------------------------------------------------------


Q3 = ["Compote de pommes", "Ananas au jus", "Tea Tree Night Mask"]


def test_missed_line():
    p = pair_lines(make_quote(Q3).lines, [wline(1, Q3[0]), wline(3, Q3[2])])
    assert (p.missed, p.merged, p.split, p.extra) == ([2], {}, {}, [])


def test_merged_lines():
    got = [wline(1, Q3[0]), wline(2, "Ananas au jus Tea Tree Night Mask")]
    p = pair_lines(make_quote(Q3).lines, got)
    assert p.merged == {3: 1}
    assert (p.missed, p.split, p.extra) == ([], {}, [])


def test_split_line():
    got = [wline(1, Q3[0]), wline(2, "Ananas au"), wline("", "jus"), wline(3, Q3[2])]
    p = pair_lines(make_quote(Q3).lines, got)
    assert p.split == {2: 2}
    assert (p.missed, p.merged, p.extra) == ([], {}, [])


def test_extra_and_duplicate_line_numbers():
    got = [
        wline(1, Q3[0]),
        wline(1, "Compote de poires"),  # duplicate N°
        wline(2, Q3[1]),
        wline(3, Q3[2]),
        wline(4, "Total HT"),  # N° the quote does not have
    ]
    p = pair_lines(make_quote(Q3).lines, got)
    assert p.paired == {1: 0, 2: 2, 3: 3}
    assert (p.missed, p.merged, p.split, p.extra) == ([], {}, {}, [1, 4])


def test_missed_and_merged_lines_count_wrong_on_every_field():
    q = make_quote(Q3)
    doc = score(
        q, wquote([wline(1, Q3[0]), wline(2, "Ananas au jus Tea Tree Night Mask")])
    )
    s = summarise([doc])
    assert s["lines"] == 3
    assert s["all_fields"]["k"] == 1
    assert [ls.status for ls in doc.lines] == ["paired", "paired", "merged"]
    assert s["structure"]["merged"] == {"lines": 1, "documents": 1}


# --- failed extractions -------------------------------------------------------------


def entry(content, finish_reason="stop", refusal=None):
    return {"content": content, "finish_reason": finish_reason, "refusal": refusal}


GOOD = wquote([wline(1, "Compote")]).model_dump_json()


@pytest.mark.parametrize(
    "bad",
    [
        entry(None, refusal="I can't help with that."),
        entry(GOOD[:40], finish_reason="length"),
        entry('{"quote_number": "Q"}'),  # fields missing
        entry(GOOD.replace('"12"', "12")),  # a number where text is required
        entry("not json"),
    ],
)
def test_failed_response_counts_as_failed_document(bad):
    wire, failure = validate(bad)
    assert wire is None and failure
    q = make_quote(["Compote", "Ananas"])
    s = summarise([score(q, wire, failure)])
    assert s["failed_documents"] == 1
    assert s["lines"] == 2
    assert s["all_fields"]["k"] == 0
    assert all(r["k"] == 0 for r in s["header"].values())


def test_good_response_validates():
    wire, failure = validate(entry(GOOD))
    assert failure is None and wire.lines[0].designation == "Compote"


# --- the mode check -------------------------------------------------------------------


EXPECTED = {"a": 2, "b": 2}


def test_mode_check_passes_on_the_plan():
    check_modes([make_quote(["x", "y"], "a"), make_quote(["x", "y"], "b")], EXPECTED)


def test_mode_check_fails_on_a_missing_group():
    with pytest.raises(ValueError):
        check_modes([make_quote(["x", "y"], "a")], EXPECTED)


def test_mode_check_fails_on_a_short_group():
    with pytest.raises(ValueError):
        check_modes([make_quote(["x", "y"], "a"), make_quote(["x"], "b")], EXPECTED)


def test_audited_mode_constant_is_seven_by_100():
    assert len(extract.EXPECTED_LINES_PER_MODE) == 7
    assert set(extract.EXPECTED_LINES_PER_MODE.values()) == {100}


# --- the cache --------------------------------------------------------------------------


def test_cache_key_changes_with_every_part():
    base = cache_key("gpt-4.1-mini", "Compote 6 colis")
    assert cache_key("gpt-4.1", "Compote 6 colis") != base
    assert cache_key("gpt-4.1-mini", "Compote 6 colis ") != base
    assert cache_key("gpt-4.1-mini", "Compote 6 colis") == base


def test_cache_key_changes_with_prompt_version(monkeypatch):
    base = cache_key("m", "t")
    monkeypatch.setattr(extract, "PROMPT_VERSION", "2")
    assert cache_key("m", "t") != base


def test_changed_prompt_without_version_bump_raises(tmp_path, monkeypatch):
    cache = Cache(tmp_path)
    cache.put("m", "t", entry(GOOD))
    assert cache.get("m", "t")["content"] == GOOD
    monkeypatch.setattr(extract, "SYSTEM_PROMPT", extract.SYSTEM_PROMPT + " Be brief.")
    with pytest.raises(StaleCacheError):
        cache.get("m", "t")


# --- the spend gate ----------------------------------------------------------------------


class FakeClient:
    def __init__(self):
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls += 1
        assert kw["temperature"] == 0
        assert kw["max_tokens"] == 4000
        return SimpleNamespace(
            model="fake-2026-01-01",
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content=GOOD, refusal=None),
                )
            ],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20),
        )


CHEAP = {"cost_high": Decimal("0.01")}


def test_client_has_timeout_and_retry_limits(monkeypatch):
    """The first full run stalled ~10 minutes on the library's default timeout.
    Building the client makes no network call."""
    from pydantic import SecretStr

    stub = SimpleNamespace(openai_api_key=SecretStr("test-not-a-key"))
    monkeypatch.setattr(extract, "Settings", lambda: stub)
    client = extract.openai_client()
    assert client.timeout == 60
    assert client.max_retries == 2


def jobs(*texts):
    return [extract.Job("layout", "rows", f"Q{i}", t) for i, t in enumerate(texts)]


def test_no_pay_never_builds_a_client(tmp_path):
    def forbidden():
        raise AssertionError("client built without --pay")

    cache = Cache(tmp_path)
    missing = unique_missing(jobs("a", "b"), cache, "m")
    used = spend(missing, cache, "m", False, CHEAP, forbidden)
    assert used["calls"] == 0
    assert list(tmp_path.iterdir()) == []


def test_over_budget_refuses_before_building_a_client(tmp_path):
    def forbidden():
        raise AssertionError("client built over budget")

    cache = Cache(tmp_path)
    over = {"cost_high": extract.MAX_SPEND + Decimal("0.01")}
    with pytest.raises(SystemExit):
        spend(["a"], cache, "m", True, over, forbidden)


def test_identical_text_costs_one_call_and_rerun_costs_none(tmp_path):
    client = FakeClient()
    cache = Cache(tmp_path)
    js = jobs("same layout text", "same layout text")
    missing = unique_missing(js, cache, "m")
    assert missing == ["same layout text"]
    spend(missing, cache, "m", True, CHEAP, lambda: client)
    assert client.calls == 1
    stored = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert stored["response_model"] == "fake-2026-01-01"
    assert stored["input_text"] == "same layout text"

    assert unique_missing(js, cache, "m") == []
    spend([], cache, "m", True, CHEAP, lambda: client)
    assert client.calls == 1


# --- the "shifted" diagnostic --------------------------------------------------------

Q5 = [
    "Compote",
    "Bonbons cassis et cola (Marks And Spencer)",
    "Thin & Crispy Dark Chocolate Chip Cookies - Pepperidge Farm",
    "Ananas au jus",
    "Tea Tree Night Mask",
]
# The smoke test's plain-columns answer for Q-2026-0001, copied by hand.
SHIFTED_ANSWER = [
    "Compote Bonbons cassis et cola (Marks And Spencer)",  # merged text: no match
    Q5[2],  # shifted
    Q5[3],  # shifted
    Q5[4],  # shifted
    "",  # empty: no match
]


def test_column_shift_is_counted_as_shifted():
    q = make_quote(Q5)
    doc = score(q, wquote([wline(i, d) for i, d in enumerate(SHIFTED_ANSWER, 1)]))
    assert doc.shifted == 3
    s = summarise([doc])
    assert s["shifted"] == {"lines": 3, "documents": 1}
    # Lines keep their N°, so the structure columns stay at zero.
    assert all(v["lines"] == 0 for v in s["structure"].values())


def test_shifted_changes_no_score():
    """Same document, wrong designations that match nothing: every score is
    identical; only the diagnostic differs."""
    q = make_quote(Q5)
    shifted = summarise(
        [score(q, wquote([wline(i, d) for i, d in enumerate(SHIFTED_ANSWER, 1)]))]
    )
    other = ["Compote Bonbons", "X", "Y", "Z", ""]
    plain = summarise([score(q, wquote([wline(i, d) for i, d in enumerate(other, 1)]))])
    assert shifted["shifted"]["lines"] == 3 and plain["shifted"]["lines"] == 0
    del shifted["shifted"], plain["shifted"]
    assert shifted == plain


def test_correct_line_with_a_duplicate_designation_is_not_shifted():
    q = make_quote(["Compote", "Compote"])
    doc = score(q, wquote([wline(1, "Compote"), wline(2, "Compote")]))
    assert doc.shifted == 0
