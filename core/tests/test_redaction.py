"""Redaction of secrets (default) and personal data (opt-in) before storage."""

import random
import re
import time

import pytest
from fastapi import HTTPException

from services import event_write
from services.redaction import redact


def test_secret_keys_are_redacted_by_default(monkeypatch):
    monkeypatch.delenv("REDACT_KEYS", raising=False)
    monkeypatch.delenv("REDACT_PATTERNS", raising=False)
    data = {"tool": "login", "args": {"username": "ann", "Password": "hunter2"},
            "headers": [{"Authorization": "Bearer x"}], "api_key": None}
    out, n = redact(data)
    assert out["args"] == {"username": "ann", "Password": "[REDACTED]"}
    assert out["headers"][0]["Authorization"] == "[REDACTED]"
    assert out["api_key"] is None  # nothing to hide
    assert n == 2
    assert data["args"]["Password"] == "hunter2"  # input untouched


def test_patterns_are_opt_in(monkeypatch):
    monkeypatch.delenv("REDACT_PATTERNS", raising=False)
    assert redact({"t": "mail ann@example.com"}) == ({"t": "mail ann@example.com"}, 0)

    monkeypatch.setenv("REDACT_PATTERNS", "email,card,phone,ipv4,iban")
    out, n = redact({"t": "ann@example.com paid 4111 1111 1111 1111 from 10.0.0.7, "
                          "call +44 20 7946 0958, IBAN DE89370400440532013000"})
    assert out["t"] == ("[REDACTED:email] paid [REDACTED:card] from [REDACTED:ipv4], "
                        "call [REDACTED:phone], IBAN [REDACTED:iban]")
    assert n == 5


def test_card_needs_luhn(monkeypatch):
    monkeypatch.setenv("REDACT_PATTERNS", "card")
    assert redact({"order": "order 1234567812345678"})[1] == 0


def test_custom_keys_and_off(monkeypatch):
    monkeypatch.setenv("REDACT_KEYS", "ssn")
    assert redact({"SSN": "123", "password": "x"})[1] == 2
    monkeypatch.setenv("REDACT_KEYS", "off")
    assert redact({"password": "x"}) == ({"password": "x"}, 0)


async def test_write_path_redacts_before_storage(monkeypatch):
    """The size check sees the redacted payload: a long password does not count."""
    class Reached(Exception):
        pass

    def stop():
        raise Reached

    monkeypatch.setattr(event_write, "MAX_EVENT_BYTES", 40)
    monkeypatch.setattr(event_write, "get_pool", stop)
    with pytest.raises(Reached):
        await event_write.write_event(tenant_id="t", agent="bot", event="e",
                                      data={"password": "p" * 100})
    with pytest.raises(HTTPException):
        await event_write.write_event(tenant_id="t", agent="bot", event="e",
                                      data={"note": "n" * 100})


# The pattern this replaced. It took quadratic time on long text without "@",
# so matches are compared against it rather than trusted to be the same.
_OLD_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def test_email_matches_are_unchanged(monkeypatch):
    monkeypatch.setenv("REDACT_PATTERNS", "email")
    rng = random.Random(1)
    for _ in range(20_000):
        text = "".join(rng.choice("ab1@@..- _%é") for _ in range(rng.randint(0, 22)))
        assert redact(text)[0] == _OLD_EMAIL.sub("[REDACTED:email]", text), repr(text)


@pytest.mark.parametrize("text", ["y" * 1_000_000, "x@" + "y" * 1_000_000, "a." * 500_000])
def test_email_pattern_is_fast_on_long_text(monkeypatch, text):
    monkeypatch.setenv("REDACT_PATTERNS", "email")
    start = time.perf_counter()
    assert redact(text)[0] == text
    assert time.perf_counter() - start < 2  # quadratic time would need many minutes


@pytest.mark.parametrize("order", ["phone,card", "card,phone", "email,phone,card,ipv4"])
def test_card_is_labelled_card_in_any_order(monkeypatch, order):
    monkeypatch.setenv("REDACT_PATTERNS", order)
    text = "card 4111 1111 1111 1111, call +44 20 7946 0958"
    assert redact(text)[0] == "card [REDACTED:card], call [REDACTED:phone]"


def test_uuids_are_not_phone_or_card_numbers(monkeypatch):
    """Event, run and tool-call ids must survive, whatever digits they contain."""
    monkeypatch.setenv("REDACT_PATTERNS", "phone,card")
    rng = random.Random(2)
    for _ in range(5_000):
        digits = "".join(rng.choice("0123456789ab") for _ in range(32))
        uid = f"{digits[:8]}-{digits[8:12]}-{digits[12:16]}-{digits[16:20]}-{digits[20:]}"
        assert redact(uid)[0] == uid
    mixed = "run 01234567-0123-7123-8123-012345678901, call +44 20 7946 0958"
    assert redact(mixed)[0] == "run 01234567-0123-7123-8123-012345678901, call [REDACTED:phone]"
