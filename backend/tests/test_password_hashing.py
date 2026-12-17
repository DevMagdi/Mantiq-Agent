"""The password hash cost is configurable, and its production default is unchanged.

The suite signs in hundreds of times per run, and at the production Argon2 cost that hashing was the
single largest cost in the wall clock (one module: 11.2s before, 4.3s after). The knobs exist so the
suite can lower the cost; the defaults must stay the production ones, or the product ships weaker
hashes because a test wanted to be faster.
"""
from __future__ import annotations

from app.core.config import Settings
from app.core.security import hash_password, needs_rehash, verify_password


def test_the_defaults_are_the_production_argon2_parameters():
    fields = Settings.model_fields
    assert fields["argon2_time_cost"].default == 3
    assert fields["argon2_memory_cost"].default == 65536
    assert fields["argon2_parallelism"].default == 4


def test_a_hash_made_under_the_configured_cost_verifies_and_needs_no_rehash():
    hashed = hash_password("Correct-Horse-Battery-9")
    assert verify_password("Correct-Horse-Battery-9", hashed)
    assert not needs_rehash(hashed), "a fresh hash must match the configured parameters"
    assert not verify_password("wrong-password", hashed)
