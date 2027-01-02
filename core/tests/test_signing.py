"""Event and erasure signatures (paper 2, A10 and A7). Infrastructure-free."""

import pytest

from services import signing

TENANT = "11111111-1111-1111-1111-111111111111"


def _event(**over):
    base = dict(tenant_id=TENANT, agent="bot", event="decision",
                data={"amount": 1830.5, "outcome": "approved"},
                parent_id=None, session_id="s1", metadata={"subject_id": "anna.berg"})
    base.update(over)
    return base


def test_sign_verify_round_trip():
    priv, pub = signing.generate_keypair()
    msg = signing.event_message(**_event())
    sig = signing.sign(priv, msg)
    assert signing.verify(pub, msg, sig)


def test_wrong_key_and_tampered_message_fail():
    priv, pub = signing.generate_keypair()
    _, other_pub = signing.generate_keypair()
    msg = signing.event_message(**_event())
    sig = signing.sign(priv, msg)
    assert not signing.verify(other_pub, msg, sig)                 # wrong key
    tampered = signing.event_message(**_event(data={"amount": 9999}))
    assert not signing.verify(pub, tampered, sig)                  # edited content


def test_canonical_message_is_order_independent():
    a = signing.event_message(**_event(data={"x": 1, "y": 2}))
    b = signing.event_message(**_event(data={"y": 2, "x": 1}))
    assert a == b


def test_a10_fabricated_event_cannot_be_signed_as_the_agent():
    # The agent registered this public key; the server/forger does not have the
    # private key.
    agent_priv, agent_pub = signing.generate_keypair()
    genuine = signing.event_message(**_event())
    assert signing.verify(agent_pub, genuine, signing.sign(agent_priv, genuine))

    # A forger appends a fabricated event and signs with their own key. It does
    # not verify against the agent's registered key: A10 is caught.
    forger_priv, _ = signing.generate_keypair()
    fake = signing.event_message(**_event(event="payout", data={"amount": 1_000_000}))
    assert not signing.verify(agent_pub, fake, signing.sign(forger_priv, fake))


def test_a7_forged_erasure_has_no_valid_authorisation():
    dpo_priv, dpo_pub = signing.generate_keypair()
    msg = signing.authorization_message(
        tenant_id=TENANT, subject_id="anna.berg", reason="DSAR", issued_at="2027-01-02T00:00:00Z")
    assert signing.verify(dpo_pub, msg, signing.sign(dpo_priv, msg))

    # A forged erasure that looks lawful still lacks the authoriser's signature:
    # signing with another key fails.
    forger_priv, _ = signing.generate_keypair()
    assert not signing.verify(dpo_pub, msg, signing.sign(forger_priv, msg))
    # A genuine signature does not cover erasing a different subject.
    other = signing.authorization_message(
        tenant_id=TENANT, subject_id="ben.okafor", reason="DSAR", issued_at="2027-01-02T00:00:00Z")
    assert not signing.verify(dpo_pub, other, signing.sign(dpo_priv, msg))
