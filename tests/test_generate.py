"""Tests for the truth rule.

These are the hinge of the whole project: if the answer key is subtly wrong,
every metric downstream is wrong in a way that will not announce itself.
"""

from random import Random

import pytest

from supplier_quote_matcher.generate import (
    apply_corruptions,
    load_catalogue,
    make_spec,
    resolve,
    split_holdout,
)

SEED = 20261204


@pytest.fixture(scope="module")
def data():
    df = load_catalogue()
    live, held_out = split_holdout(df, Random(SEED))
    return live, held_out, set(held_out["code"])


def test_held_out_source_is_absent(data):
    """Without this class, precision is unmeasurable: a system that always
    returns its best guess would score perfectly."""
    live, held_out, held_codes = data
    row = held_out.iloc[0]
    spec = apply_corruptions(make_spec(row), row, Random(SEED), ["name_exact"])

    cls, codes = resolve(spec, live, held_codes)

    assert cls == "absent"
    assert codes == []


def test_brand_omission_can_widen_to_ambiguous(data):
    """The information-destroying case: the field is gone, not reworded, so
    the truth rule falls back to name alone."""
    live, _, held_codes = data

    grouped = live.groupby("name_key")["brand_key"].nunique()
    shared = grouped[grouped > 1]
    assert len(shared) > 0, "catalogue has no multi-brand name group"
    row = live[live["name_key"] == shared.index[0]].iloc[0]

    spec = apply_corruptions(
        make_spec(row), row, Random(SEED), ["ref_absent", "brand_omitted"]
    )
    cls, codes = resolve(spec, live, held_codes)

    assert cls == "ambiguous"
    assert len(codes) > 1
    assert row["code"] in codes


@pytest.mark.parametrize("tag", ["name_case", "name_deaccent"])
def test_information_preserving_corruptions_do_not_change_class(data, tag):
    """If these changed the class, the labels would be leaking the difficulty
    of the line into the answer key."""
    live, _, held_codes = data
    row = live.iloc[0]

    before = resolve(
        apply_corruptions(make_spec(row), row, Random(SEED), ["ref_absent"]),
        live,
        held_codes,
    )
    after = resolve(
        apply_corruptions(make_spec(row), row, Random(SEED), ["ref_absent", tag]),
        live,
        held_codes,
    )

    assert before == after


def test_exact_reference_always_resolves_uniquely(data):
    """A correctly cited barcode resolves to one code, whatever the
    designation does."""
    live, _, held_codes = data
    row = live.iloc[0]
    spec = apply_corruptions(
        make_spec(row), row, Random(SEED), ["ref_exact", "name_case", "brand_omitted"]
    )

    cls, codes = resolve(spec, live, held_codes)

    assert cls == "unique"
    assert codes == [row["code"]]


def test_holdout_split_is_deterministic():
    """Same seed, same split. Reproducibility is not optional for an eval set."""
    df = load_catalogue()
    a_live, a_held = split_holdout(df, Random(SEED))
    _, b_held = split_holdout(df, Random(SEED))

    assert list(a_held["code"]) == list(b_held["code"])
    assert len(a_live) + len(a_held) == len(df)
    assert set(a_live["code"]).isdisjoint(set(a_held["code"]))
