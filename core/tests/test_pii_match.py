"""Linking untagged personal data to a subject (paper 2, E2 residual mention).

Infrastructure-free. Reproduces the experiment's leftover: a note tagged to Ben
that names Anna, which erasing Anna by id misses, and shows the index links it.
"""

from services.pii_match import Match, SubjectIndex, detect_identifiers, value_hash

NAME, EMAIL, PHONE = "Anna Berg", "anna.berg@example.com", "+34 600 112 233"
ANNA_CLAIM = f"Hello, this is {NAME} ({EMAIL}, {PHONE}). My car was damaged, claim C-A1."
BEN_NOTE = f"Ben says his neighbour {NAME} saw the accident."


def _index() -> SubjectIndex:
    idx = SubjectIndex()
    # Learn Anna from her own tagged events.
    idx.learn_event_text("anna.berg", ANNA_CLAIM, names=[NAME])
    idx.add_identifier("ben.okafor", "ben@okafor.example", "email")
    return idx


def test_detect_identifiers_finds_email_and_phone_not_claim_id():
    kinds = {k for k, *_ in detect_identifiers(ANNA_CLAIM)}
    assert "email" in kinds and "phone" in kinds
    # "C-A1" is not a phone/card number.
    assert all(lit not in ("C-A1", "C-A1.") for _k, lit, *_ in detect_identifiers(ANNA_CLAIM))


def test_untagged_name_mention_links_to_subject_for_review():
    idx = _index()
    matches = idx.match(BEN_NOTE, exclude_subject="ben.okafor")
    names = [m for m in matches if m.kind == "name"]
    assert len(names) == 1
    m = names[0]
    assert m.subject_id == "anna.berg" and m.confidence == "review"
    assert BEN_NOTE[m.start:m.end] == NAME  # span is exact, for redaction


def test_identifier_mention_links_with_auto_confidence():
    idx = _index()
    text = f"forwarded from {EMAIL} about the claim"
    matches = idx.match(text, exclude_subject="ben.okafor")
    assert any(m.subject_id == "anna.berg" and m.kind == "email" and m.confidence == "auto" for m in matches)


def test_exclude_subject_skips_own_data():
    idx = _index()
    # Anna's own claim, seen as Anna's event, reports no *other* subject.
    assert idx.match(ANNA_CLAIM, exclude_subject="anna.berg") == []


def test_phone_matches_despite_formatting():
    idx = SubjectIndex()
    idx.add_identifier("anna.berg", PHONE, "phone")
    # Same number, different spacing/punctuation.
    text = "call +34-600-112-233 back"
    assert any(m.subject_id == "anna.berg" and m.kind == "phone" for m in idx.match(text))


def test_whole_word_name_only():
    idx = SubjectIndex()
    idx.add_name("anna.berg", "Anna")
    assert idx.match("met Annabelle today") == []  # not a match inside a longer word
    assert [m.subject_id for m in idx.match("met Anna today")] == ["anna.berg"]


def test_forget_subject_clears_index():
    idx = _index()
    idx.forget_subject("anna.berg")
    assert idx.match(BEN_NOTE) == []
    assert idx.match(f"mail {EMAIL}") == []


def test_value_hash_is_stable_and_format_insensitive():
    assert value_hash("+34 600 112 233", identifier=True) == value_hash("+34-600-112-233", identifier=True)
    assert value_hash("ANNA@x.com", identifier=True) == value_hash("anna@x.com", identifier=True)
    # No plaintext in the hash.
    assert "anna" not in value_hash("anna@x.com", identifier=True)
