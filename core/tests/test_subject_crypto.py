"""Crypto-shredding primitives: seal/open, key wrap, and the key provider.

Infrastructure-free: no Postgres, no Redis. Proves the erasure guarantee at the
crypto layer, that destroying the key makes the ciphertext unreadable (so a
later VACUUM is housekeeping, not part of the erasure), and that an envelope
carries no plaintext and cannot be moved to another subject.
"""

import json

import pytest

from services import subject_crypto as sc

TENANT = "11111111-1111-1111-1111-111111111111"
SUBJECT = "anna.berg"
SECRET = "Anna Berg, anna.berg@example.com, +34 600 112 233"


def test_seal_open_round_trip():
    dek = sc.new_data_key()
    env = sc.seal(dek, SECRET, TENANT, SUBJECT)
    assert sc.is_envelope(env)
    assert sc.open_envelope(dek, env, TENANT, SUBJECT) == SECRET


def test_envelope_is_json_safe_and_holds_no_plaintext():
    dek = sc.new_data_key()
    env = sc.seal(dek, SECRET, TENANT, SUBJECT)
    blob = json.dumps(env)  # must serialise as-is into events.data
    for marker in ("Anna Berg", "anna.berg@example.com", "+34 600 112 233"):
        assert marker not in blob


def test_is_envelope_rejects_plain_values():
    assert not sc.is_envelope({"text": "hello"})
    assert not sc.is_envelope("hello")
    assert not sc.is_envelope({sc.ENVELOPE_MARKER: 999})  # unknown version


def test_tampered_ciphertext_is_rejected():
    dek = sc.new_data_key()
    env = sc.seal(dek, SECRET, TENANT, SUBJECT)
    raw = sc._b64d(env["ct"])
    env["ct"] = sc._b64e(bytes([raw[0] ^ 0x01]) + raw[1:])  # guaranteed bit flip
    with pytest.raises(sc.CryptoShredded):
        sc.open_envelope(dek, env, TENANT, SUBJECT)


def test_envelope_cannot_be_opened_under_another_subject():
    dek = sc.new_data_key()
    env = sc.seal(dek, SECRET, TENANT, SUBJECT)
    with pytest.raises(sc.CryptoShredded):
        sc.open_envelope(dek, env, TENANT, "someone.else")


def test_wrong_data_key_cannot_open():
    env = sc.seal(sc.new_data_key(), SECRET, TENANT, SUBJECT)
    with pytest.raises(sc.CryptoShredded):
        sc.open_envelope(sc.new_data_key(), env, TENANT, SUBJECT)


def test_wrap_unwrap_round_trip_and_wrong_master():
    master, other = sc.new_data_key(), sc.new_data_key()
    dek = sc.new_data_key()
    wrapped = sc.wrap_key(master, dek, TENANT, SUBJECT)
    assert dek not in wrapped  # raw key not present in the wrap
    assert sc.unwrap_key(master, wrapped, TENANT, SUBJECT) == dek
    with pytest.raises(Exception):
        sc.unwrap_key(other, wrapped, TENANT, SUBJECT)


async def test_provider_creates_stable_key_then_shreds():
    provider = sc.LocalKeyProvider(sc.new_data_key())
    k1 = await provider.data_key(TENANT, SUBJECT)
    k2 = await provider.data_key(TENANT, SUBJECT)
    assert k1 == k2  # stable across calls

    env = sc.seal(k1, SECRET, TENANT, SUBJECT)
    assert sc.open_envelope(k1, env, TENANT, SUBJECT) == SECRET

    # Crypto-shred: destroy the key. The ciphertext in `env` still exists (as a
    # dead tuple / WAL / backup would), but nothing can open it now.
    assert await provider.destroy(TENANT, SUBJECT) is True
    assert await provider.destroy(TENANT, SUBJECT) is False  # idempotent
    assert await provider.data_key(TENANT, SUBJECT, create=False) is None

    # A fresh key for the same subject is a different key, so the old envelope
    # stays unreadable: erasure is irreversible.
    k3 = await provider.data_key(TENANT, SUBJECT)
    assert k3 != k1
    with pytest.raises(sc.CryptoShredded):
        sc.open_envelope(k3, env, TENANT, SUBJECT)


async def test_provider_isolates_subjects():
    provider = sc.LocalKeyProvider(sc.new_data_key())
    await provider.data_key(TENANT, "ben.okafor")
    await provider.data_key(TENANT, SUBJECT)
    # Erasing one subject leaves the other's key intact.
    await provider.destroy(TENANT, SUBJECT)
    assert await provider.data_key(TENANT, "ben.okafor", create=False) is not None


def test_master_key_from_env(monkeypatch):
    monkeypatch.delenv("ZIZKADB_MASTER_KEY", raising=False)
    monkeypatch.setenv("ENV", "development")
    assert len(sc.master_key_from_env()) == 32  # dev fallback

    monkeypatch.setenv("ENV", "production")
    with pytest.raises(RuntimeError):
        sc.master_key_from_env()

    good = sc._b64e(sc.new_data_key())
    monkeypatch.setenv("ZIZKADB_MASTER_KEY", good)
    assert len(sc.master_key_from_env()) == 32

    monkeypatch.setenv("ZIZKADB_MASTER_KEY", sc._b64e(b"tooshort"))
    with pytest.raises(ValueError):
        sc.master_key_from_env()
