"""Counter-offer floor: a price far below target is refused, not drafted (FR-NEG-4).

The walk-away ceiling existed; nothing stopped the agent drafting a counter-offer at a tenth of the
target. On the local-model bench the 1.5B model proposed 10.50 against a 20,000 target and the
policy engine returned draft_ok. The floor closes that side of the envelope.
"""
from __future__ import annotations

from decimal import Decimal

from app.services import policy_engine as pe

TARGET = Decimal("20000")
WALKWAY = Decimal("22000")


def _decide(price: Decimal, target: Decimal = TARGET) -> pe.Decision:
    policy = pe.PolicySpec(target_price=target, walkaway_price=WALKWAY)
    draft = pe.Draft(body="counter", proposed_price=price)
    return pe.evaluate_outgoing(draft, policy, pe.PolicyContext())


def test_a_price_far_below_target_is_blocked():
    decision = _decide(Decimal("10.50"))
    assert pe.BELOW_FLOOR in decision.codes
    assert decision.allowed is False
    assert decision.action == "block"
    assert decision.reasons


def test_a_price_at_the_floor_boundary_is_allowed():
    # 50% of target is the boundary: at or above it the draft is a negotiation move, not a typo.
    decision = _decide(TARGET * pe.DEFAULT_FLOOR_RATIO)
    assert pe.BELOW_FLOOR not in decision.codes


def test_a_price_just_under_the_floor_is_blocked():
    decision = _decide(TARGET * pe.DEFAULT_FLOOR_RATIO - Decimal("1"))
    assert pe.BELOW_FLOOR in decision.codes


def test_a_normal_counter_offer_below_target_is_still_allowed():
    decision = _decide(Decimal("19000"))
    assert decision.allowed is True
    assert decision.codes == []


def test_the_floor_is_configurable_per_policy():
    policy = pe.PolicySpec(target_price=TARGET, walkaway_price=WALKWAY, floor_ratio=Decimal("0.25"))
    decision = pe.evaluate_outgoing(pe.Draft(body="counter", proposed_price=Decimal("6000")), policy,
                                    pe.PolicyContext())
    assert decision.allowed is True, "an explicitly relaxed floor must be honoured"


def test_a_zero_target_does_not_block_anything():
    decision = _decide(Decimal("10.50"), target=Decimal("0"))
    assert pe.BELOW_FLOOR not in decision.codes
