"""SDK redaction: same rules as core/services/redaction.py."""

from __future__ import annotations

import random
import re
import time

import pytest

from zizkadb.redaction import Redactor


def _redact(text: str, patterns: list[str]) -> str:
    return Redactor(patterns).apply({"t": text}, None)[0]["t"]


# The pattern this replaced. It took quadratic time on long text without "@",
# so matches are compared against it rather than trusted to be the same.
_OLD_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def test_email_matches_are_unchanged():
    rng = random.Random(1)
    for _ in range(20_000):
        text = "".join(rng.choice("ab1@@..- _%é") for _ in range(rng.randint(0, 22)))
        assert _redact(text, ["email"]) == _OLD_EMAIL.sub("[REDACTED:email]", text), repr(text)


@pytest.mark.parametrize("text", ["y" * 1_000_000, "x@" + "y" * 1_000_000, "a." * 500_000])
def test_email_pattern_is_fast_on_long_text(text):
    start = time.perf_counter()
    assert _redact(text, ["email"]) == text
    assert time.perf_counter() - start < 2  # quadratic time would need many minutes


@pytest.mark.parametrize("order", ["phone,card", "card,phone", "email,phone,card,ipv4"])
def test_card_is_labelled_card_in_any_order(order):
    text = "card 4111 1111 1111 1111, call +44 20 7946 0958"
    assert _redact(text, order.split(",")) == "card [REDACTED:card], call [REDACTED:phone]"
