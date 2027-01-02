"""Link personal data to a subject even when the event is not tagged with one.

The problem (paper 2, experiment E2): erasure works by ``subject_id``, but a
mention can arrive untagged, for example a note on Ben's case that names his
neighbour Anna. Erasing Anna by id never touches it, so her name survives.

The fix has two halves, both built on this module:

- At ingest, learn each subject's personal data from the events that *are*
  tagged with their ``subject_id`` and keep it in a :class:`SubjectIndex` as
  **hashes** (so the index is not itself a new plaintext store of personal
  data). Then match later content against the index to find which subject an
  untagged value belongs to, so the write path can key it to that subject.
- At erasure, the same matching finds residual mentions the id filter missed.

Confidence is split so the system never silently acts on a guess:

- ``auto``   strong identifiers (email, phone, card, IBAN). Safe to act on:
             two people rarely share an email or card number.
- ``review`` a bare name. Names collide, so a match is surfaced for a DPO to
             confirm, not erased on its own.

Identifier detection reuses the write-path redactor's patterns so "what counts
as personal data" is defined in one place (:mod:`services.redaction`).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass

from services.redaction import _PATTERNS, _luhn_ok

# Identifier kinds we match on with high confidence. "ipv4" is intentionally
# excluded: an IP is rarely a stable personal identifier and collides heavily.
_AUTO_KINDS = ("email", "phone", "card", "iban")

_WORD = re.compile(r"\w+", re.UNICODE)


def normalize(value: str) -> str:
    """Fold a value so trivial formatting differences still match: Unicode
    NFKC, lowercase, and (for identifiers) drop spaces and the common phone
    punctuation. Names keep their internal spaces."""
    v = unicodedata.normalize("NFKC", value).strip().lower()
    return v


def _normalize_identifier(value: str) -> str:
    return re.sub(r"[\s().+-]", "", normalize(value))


def value_hash(value: str, *, identifier: bool) -> str:
    """Stable SHA-256 of a normalised value, for the hashed index."""
    norm = _normalize_identifier(value) if identifier else normalize(value)
    return hashlib.sha256(("zizkadb-pii-v1\n" + norm).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Match:
    subject_id: str
    kind: str            # email | phone | card | iban | name
    confidence: str      # "auto" | "review"
    value: str           # the literal text matched (for redaction of the span)
    start: int
    end: int


def detect_identifiers(text: str) -> list[tuple[str, str, int, int]]:
    """Find strong identifiers in text: (kind, literal, start, end).

    Uses the redactor's compiled patterns. Mirrors its UUID/Luhn guards so an
    order id or a UUID is not misread as a phone or card number."""
    out: list[tuple[str, str, int, int]] = []
    for kind in _AUTO_KINDS:
        pat = _PATTERNS[kind]
        # Newer redactor patterns carry a leading capture group (an optional "@"
        # for email, a UUID guard for phone/card); older ones have none. Read
        # group 1 only when the pattern actually has it, so this works with both.
        has_group = pat.groups >= 1
        for m in pat.finditer(text):
            g1 = m.group(1) if has_group else None
            if kind == "email" and has_group and not g1:
                continue  # a bare token, not an address
            if kind in ("phone", "card") and g1:
                continue  # a UUID, not a phone/card number
            literal = m.group(0)
            if kind == "card" and not _luhn_ok(re.sub(r"\D", "", literal)):
                continue
            out.append((kind, literal, m.start(), m.end()))
    return out


class SubjectIndex:
    """A per-tenant map from hashed personal-data values to a subject.

    Holds only hashes of identifiers and the normalised name strings needed to
    search free text. Erasing a subject drops their entries (see
    :meth:`forget_subject`)."""

    def __init__(self) -> None:
        # identifier value_hash -> (subject_id, kind)
        self._ids: dict[str, tuple[str, str]] = {}
        # subject_id -> set of normalised names (kept to scan free text)
        self._names: dict[str, set[str]] = {}

    def add_identifier(self, subject_id: str, value: str, kind: str) -> None:
        self._ids[value_hash(value, identifier=True)] = (subject_id, kind)

    def add_name(self, subject_id: str, name: str) -> None:
        norm = normalize(name)
        if norm:
            self._names.setdefault(subject_id, set()).add(norm)

    def learn_event_text(self, subject_id: str, text: str, names: list[str] | None = None) -> None:
        """Harvest a tagged event's identifiers (and any known names) for the
        subject, so later untagged mentions of them can be linked."""
        for kind, literal, _s, _e in detect_identifiers(text):
            self.add_identifier(subject_id, literal, kind)
        for name in names or []:
            self.add_name(subject_id, name)

    def forget_subject(self, subject_id: str) -> None:
        self._ids = {h: v for h, v in self._ids.items() if v[0] != subject_id}
        self._names.pop(subject_id, None)

    def match(self, text: str, *, exclude_subject: str | None = None) -> list[Match]:
        """Every subject a piece of text refers to.

        ``exclude_subject`` skips the event's own subject, so only *other*
        subjects' data in the text is reported. Results are sorted by span."""
        matches: list[Match] = []

        for kind, literal, start, end in detect_identifiers(text):
            hit = self._ids.get(value_hash(literal, identifier=True))
            if hit and hit[0] != exclude_subject:
                matches.append(Match(hit[0], hit[1], "auto", literal, start, end))

        lowered = text.lower()
        for subject_id, names in self._names.items():
            if subject_id == exclude_subject:
                continue
            for name in names:
                for m in re.finditer(re.escape(name), lowered):
                    # Whole-word only, so "anna" does not hit "annabelle".
                    before = m.start() == 0 or not lowered[m.start() - 1].isalnum()
                    after = m.end() == len(lowered) or not lowered[m.end()].isalnum()
                    if before and after:
                        matches.append(
                            Match(subject_id, "name", "review", text[m.start():m.end()], m.start(), m.end())
                        )

        return sorted(matches, key=lambda x: (x.start, x.end))
