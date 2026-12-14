"""Tests for match.py: routes, guard, scoring, threshold choice, GTIN, split.

No database, no API. Every expected value is written by hand here, never
taken from match.py's output.
"""

import json
import math

import pytest

from supplier_quote_matcher.match import (
    AUTO,
    BARCODE,
    HUMAN,
    R_DISAGREE,
    R_LOW_MARGIN,
    R_NO_DESC,
    R_NOT_FOUND,
    VECTOR,
    CatalogueHit,
    CatalogueIndex,
    Decision,
    decide,
    ensure_operating_point,
    gtin14,
    is_correct_auto,
    select_threshold,
    validate_split,
)
from supplier_quote_matcher.retrieve import Candidate


def cands(*pairs):
    return [Candidate(code, sim, "vector") for code, sim in pairs]


SIX = cands(
    ("A", 0.95), ("B", 0.80), ("C", 0.70), ("D", 0.60), ("E", 0.50), ("F", 0.40)
)


# --- routes ---------------------------------------------------------------


def test_barcode_agrees_with_description_is_auto():
    d = decide("111", CatalogueHit("C", True, "exact"), SIX, threshold=0.5)
    assert (d.route, d.path, d.approved_code, d.reason) == (AUTO, BARCODE, "C", None)


def test_guard_sends_swapped_barcode_to_a_person():
    # The barcode names F, which is 6th for this description: outside top-5.
    d = decide("999", CatalogueHit("F", True, "exact"), SIX, threshold=0.0)
    assert (d.route, d.path, d.reason) == (HUMAN, BARCODE, R_DISAGREE)
    assert d.approved_code is None
    assert d.barcode_code == "F"


def test_barcode_found_without_description():
    d = decide("111", CatalogueHit("A", False, "exact"), SIX, threshold=0.0)
    assert (d.route, d.reason) == (HUMAN, R_NO_DESC)


def test_barcode_not_in_catalogue():
    d = decide("123", None, SIX, threshold=0.0)
    assert (d.route, d.path, d.reason) == (HUMAN, BARCODE, R_NOT_FOUND)


# Exactly representable in binary: 0.75 - 0.5 == 0.25 with no rounding.
# (0.95 - 0.80 is 0.1499999999999999 in binary, below the literal 0.15.)
EXACT = cands(("A", 0.75), ("B", 0.5), ("C", 0.25))


def test_no_ref_margin_at_threshold_is_auto():
    d = decide("", None, EXACT, threshold=0.25)
    assert (d.route, d.path, d.approved_code) == (AUTO, VECTOR, "A")


def test_no_ref_low_margin_goes_to_a_person():
    d = decide("", None, EXACT, threshold=0.375)
    assert (d.route, d.path, d.reason) == (HUMAN, VECTOR, R_LOW_MARGIN)


def test_stored_threshold_round_trips_exactly(tmp_path):
    # A margin that is NOT a short decimal: 0.95 - 0.80 = 0.1499999999999999...
    # If the file rounded it (to 0.15, or to 6 places), this line would flip
    # from auto to a person.
    line = cands(("A", 0.95), ("B", 0.80))
    margin = 0.95 - 0.80
    assert margin != 0.15
    path = tmp_path / "operating_point.json"
    ensure_operating_point(path, {"target_precision": 0.99, "threshold": margin})
    stored = json.loads(path.read_text(encoding="utf-8"))["threshold"]
    assert stored == margin
    d = decide("", None, line, threshold=stored)
    assert (d.route, d.approved_code) == (AUTO, "A")
    # And reading it back through ensure_operating_point reproduces it.
    again, created = ensure_operating_point(
        path, {"target_precision": 0.99, "threshold": margin}
    )
    assert not created and again["threshold"] == margin


def test_one_float_step_above_margin_goes_to_a_person():
    # The other side of the boundary: >= with no tolerance. Any epsilon in the
    # comparison would approve this line.
    line = cands(("A", 0.95), ("B", 0.80))
    margin = 0.95 - 0.80
    d = decide("", None, line, threshold=math.nextafter(margin, 1))
    assert (d.route, d.reason) == (HUMAN, R_LOW_MARGIN)


def test_no_threshold_approves_nothing_on_vector_path():
    d = decide("  ", None, SIX, threshold=None)
    assert (d.route, d.reason) == (HUMAN, R_LOW_MARGIN)


def test_single_candidate_has_no_margin():
    d = decide("", None, cands(("A", 0.99)), threshold=0.0)
    assert (d.route, d.reason, d.margin) == (HUMAN, R_LOW_MARGIN, None)


@pytest.mark.parametrize(
    "ref,hit",
    [
        ("999", CatalogueHit("F", True, "exact")),
        ("111", CatalogueHit("A", False, "exact")),
        ("123", None),
        ("", None),
    ],
)
def test_every_person_decision_carries_top3(ref, hit):
    d = decide(ref, hit, SIX, threshold=1.0)
    assert d.route == HUMAN
    assert d.reason is not None
    assert d.top3 == (("A", 0.95), ("B", 0.80), ("C", 0.70))


# --- scoring --------------------------------------------------------------


def auto(code):
    return Decision(AUTO, VECTOR, code, None, 0.2, ())


def test_auto_on_unique_with_truth_code_is_correct():
    assert is_correct_auto(auto("X"), "unique", ["X"])


def test_auto_on_ambiguous_twin_is_an_error():
    assert not is_correct_auto(auto("X"), "ambiguous", ["X", "Y"])


def test_auto_on_absent_is_an_error():
    assert not is_correct_auto(auto("X"), "absent", [])


def test_auto_on_unique_with_wrong_code_is_an_error():
    assert not is_correct_auto(auto("Y"), "unique", ["X"])


def test_person_decision_is_never_a_correct_auto():
    d = Decision(HUMAN, VECTOR, None, R_LOW_MARGIN, 0.0, ())
    assert not is_correct_auto(d, "unique", ["X"])


# --- threshold selection --------------------------------------------------


def test_select_threshold_hand_built():
    # margins: 0.01 wrong, 0.02 right, 0.03 wrong, 0.10 right, 0.20 right
    margins = [0.01, 0.02, 0.03, 0.10, 0.20, None]
    correct = [False, True, False, True, True, True]
    # t=0.01: 3/5 = 0.60; t=0.02: 3/4 = 0.75; t=0.03: 2/3; t=0.10: 2/2
    assert select_threshold(margins, correct, 0.60) == 0.01
    assert select_threshold(margins, correct, 0.70) == 0.02
    assert select_threshold(margins, correct, 0.95) == 0.10


def test_select_threshold_exact_fraction_at_target():
    margins = [i / 1000 for i in range(100)]
    correct = [False] + [True] * 99
    assert select_threshold(margins, correct, 0.99) == 0.0  # 99/100 meets 0.99


def test_select_threshold_none_when_unreachable():
    assert select_threshold([0.1, 0.2], [False, False], 0.5) is None
    assert select_threshold([None], [True], 0.5) is None


# --- GTIN-14 --------------------------------------------------------------


def test_gtin14_upc12_matches_ean13_catalogue_code():
    index = CatalogueIndex([("0036000291452", True)])
    hit = index.lookup("036000291452")
    assert hit == CatalogueHit("0036000291452", True, "gtin14")


def test_exact_match_is_tried_first():
    index = CatalogueIndex([("0036000291452", True)])
    assert index.lookup("0036000291452").how == "exact"


def test_short_supplier_sku_is_not_padded():
    assert gtin14("12345") is None
    assert CatalogueIndex([("00012345", True)]).lookup("12345") is None


def test_wrong_check_digit_is_not_padded():
    assert gtin14("036000291453") is None
    assert CatalogueIndex([("0036000291452", True)]).lookup("036000291453") is None


def test_valid_ean8_pads_to_14():
    assert gtin14("96385074") == "00000096385074"


def test_gtin_collision_in_catalogue_raises():
    with pytest.raises(AssertionError, match="GTIN-14"):
        CatalogueIndex([("036000291452", True), ("0036000291452", True)])


# --- split validation -----------------------------------------------------

# 7 modes; tuning per decision 014 is 30 per mode, 20 for two of them.
TUNING = {
    "absent": 20,
    "ambiguous_targeted": 20,
    "baseline_name": 30,
    "baseline_ref": 30,
    "brand_omitted": 30,
    "name_case": 30,
    "name_deaccent": 30,
}


def fake_world(test_per_mode):
    records, tuning, test = [], [], []
    n = 0
    for mode in sorted(TUNING):
        for i in range(TUNING[mode] + test_per_mode[mode]):
            n += 1
            key = ("Q", n)
            records.append({"key": key, "mode": mode})
            (tuning if i < TUNING[mode] else test).append(list(key))
    manifest = {"lines_by_mode": {m: TUNING[m] + test_per_mode[m] for m in TUNING}}
    return records, {"tuning": tuning, "test": test}, manifest


def test_validate_split_accepts_190_plus_510():
    per_mode = {
        m: (80 if m in ("absent", "ambiguous_targeted") else 70) for m in TUNING
    }
    records, split, manifest = fake_world(per_mode)
    validate_split(split, records, manifest)


def test_validate_split_rejects_189_plus_511():
    per_mode = {
        m: (80 if m in ("absent", "ambiguous_targeted") else 70) for m in TUNING
    }
    records, split, manifest = fake_world(per_mode)
    split["test"].append(split["tuning"].pop())
    with pytest.raises(AssertionError, match="189 tuning"):
        validate_split(split, records, manifest)


def test_validate_split_rejects_unknown_key():
    per_mode = {
        m: (80 if m in ("absent", "ambiguous_targeted") else 70) for m in TUNING
    }
    records, split, manifest = fake_world(per_mode)
    split["test"][0] = ["Q-UNKNOWN", 1]
    with pytest.raises(AssertionError, match="not in current data"):
        validate_split(split, records, manifest)


def test_split_file_is_plain_json_keys():
    per_mode = {
        m: (80 if m in ("absent", "ambiguous_targeted") else 70) for m in TUNING
    }
    _, split, _ = fake_world(per_mode)
    assert json.loads(json.dumps(split)) == split
