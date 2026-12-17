"""Properties for the arithmetic that decides money, quantities and dates.

Example-based tests pin the cases somebody thought of. These pin the rules that must hold for every
input: rounding is idempotent, a total is the sum of its parts within rounding, a conversion round
trips, a saving never has the wrong sign, a date difference never has the wrong direction.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from app.services import numbers

# Amounts a procurement system can see: cents to billions, no NaN, no infinity.
AMOUNTS = st.decimals(min_value=Decimal("-1e12"), max_value=Decimal("1e12"), allow_nan=False,
                      allow_infinity=False, places=6)
POSITIVE = st.decimals(min_value=Decimal("0.0001"), max_value=Decimal("1e9"), allow_nan=False,
                       allow_infinity=False, places=6)
RATES = st.decimals(min_value=Decimal("0.0001"), max_value=Decimal("10000"), allow_nan=False,
                    allow_infinity=False, places=8)

UNITS = st.sampled_from(["t", "kg", "g", "m", "cm", "l", "ml", "pcs", "box"])


@settings(max_examples=200, deadline=None)
@given(AMOUNTS)
def test_rounding_is_idempotent(value: Decimal):
    once = numbers.money(value, 2)
    assert numbers.money(once, 2) == once
    assert once.as_tuple().exponent == -2, "money(x, 2) must carry exactly two decimal places"


@settings(max_examples=200, deadline=None)
@given(st.lists(AMOUNTS, max_size=25))
def test_a_total_is_the_sum_of_its_parts_within_rounding(values: list[Decimal]):
    """Rounding each line then adding must equal rounding the sum, up to one cent per line."""
    total = numbers.money(sum(values, Decimal(0)), 2)
    parts = sum((numbers.money(value, 2) for value in values), Decimal(0))
    assert abs(total - parts) <= Decimal("0.01") * len(values)


@settings(max_examples=200, deadline=None)
@given(AMOUNTS, RATES)
def test_an_fx_conversion_round_trips(amount: Decimal, rate: Decimal):
    converted = numbers.fx_convert(amount, rate)
    # The invariant is about amounts, not dust: once the converted figure is at least one unit, the
    # 4-decimal quantum is a rounding detail. Below that, quantisation is the dominant term and a
    # round trip cannot be exact by construction.
    if abs(converted) < Decimal("1"):
        # Vacuous, not filtered: `assume` here threw away most draws (a rate of 0.0001 against a small
        # amount converts to dust), and hypothesis fails a test whose examples are mostly filtered with
        # FailedHealthCheck — intermittently, which is what made this look like a conversion bug.
        return
    back = numbers.fx_convert(converted, Decimal(1) / rate)
    # Two quantisations at 4 decimal places, so the tolerance is relative to the magnitude plus one
    # unit of the last place; anything looser would hide a real conversion error.
    tolerance = max(abs(amount) * Decimal("0.0002"), Decimal("0.02"))
    assert abs(back - amount) <= tolerance, f"{amount} -> {converted} -> {back}"


@settings(max_examples=200, deadline=None)
@given(POSITIVE, UNITS, UNITS)
def test_a_quantity_conversion_round_trips(quantity: Decimal, from_unit: str, to_unit: str):
    converted = numbers.convert_quantity(quantity, from_unit, to_unit)
    # Same scoping as the FX property: below one hundredth of a unit the stored quantum is the
    # dominant term, so a round trip is a statement about dust rather than about conversion.
    # Vacuous cases return instead of being filtered out with `assume`: for a pair with a large factor
    # (g -> t is 1e-6) most draws land under one hundredth of a unit, so the filter rejected the majority
    # of examples and hypothesis failed the test intermittently with FailedHealthCheck rather than on an
    # arithmetic counterexample. The property is unchanged; only the way impossible cases are skipped is.
    if converted is None or abs(converted) < Decimal("0.01"):
        return
    back = numbers.convert_quantity(converted, to_unit, from_unit)
    if back is None:
        return
    tolerance = max(abs(quantity) * Decimal("0.002"), Decimal("0.01"))
    assert abs(back - quantity) <= tolerance, f"{quantity} {from_unit} -> {converted} {to_unit} -> {back}"


@settings(max_examples=200, deadline=None)
@given(POSITIVE, POSITIVE)
def test_savings_never_has_the_wrong_sign(initial: Decimal, final: Decimal):
    result = numbers.savings(initial, final)
    # savings() rounds each side before subtracting, so the reported figure is the difference of the
    # rounded amounts; it may differ from the rounded difference by one unit of the last place.
    assert result["savings"] == numbers.money(numbers.money(initial) - numbers.money(final))
    assert abs(result["savings"] - numbers.money(initial - final)) <= Decimal("0.0001")
    if final <= initial:
        assert result["savings"] >= 0 and result["savings_pct"] >= 0
    else:
        assert result["savings"] <= 0 and result["savings_pct"] <= 0


@settings(max_examples=100, deadline=None)
@given(st.integers(min_value=0, max_value=3650), st.integers(min_value=0, max_value=3650))
def test_days_between_points_the_way_the_dates_do(earlier: int, later: int):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    from datetime import timedelta

    a, b = start + timedelta(days=earlier), start + timedelta(days=later)
    assert numbers.days_between(a, b) == later - earlier
    assert numbers.days_between(b, a) == earlier - later


#: Every unit in the conversion table, so the sweep below covers pairs the strategy never draws.
_ALL_UNITS = [unit for dimension in numbers.UNIT_TABLE.values() for unit in dimension]


def test_every_unit_pair_round_trips_at_its_boundaries():
    """The deterministic counterpart of the property above.

    A randomised property proves nothing about the pairs it never draws, and a filtered property can pass
    by drawing almost nothing. This walks every ordered pair that has a factor, at magnitudes on both
    sides of the "below one hundredth of a unit" line the property scopes out, and asserts the same
    tolerance. It is the test that would catch a wrong factor in the table.
    """
    quantities = [Decimal(value) for value in
                  ("0.0001", "0.00011", "0.001", "0.0101", "0.1", "1", "10", "999.999",
                   "1000000", "1234567.890123", "1000000000")]
    checked = 0
    for from_unit in _ALL_UNITS:
        for to_unit in _ALL_UNITS:
            if numbers.unit_factor(from_unit, to_unit) is None:
                continue
            for quantity in quantities:
                converted = numbers.convert_quantity(quantity, from_unit, to_unit)
                if converted is None or abs(converted) < Decimal("0.01"):
                    continue
                back = numbers.convert_quantity(converted, to_unit, from_unit)
                assert back is not None, f"{quantity} {from_unit}->{to_unit} does not convert back"
                tolerance = max(abs(quantity) * Decimal("0.002"), Decimal("0.01"))
                assert abs(back - quantity) <= tolerance, (
                    f"{quantity} {from_unit} -> {converted} {to_unit} -> {back}")
                checked += 1
    assert checked > 100, f"the sweep must actually exercise the table (checked {checked})"
