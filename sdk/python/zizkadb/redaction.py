"""Redact personal data and secrets in the SDK, before an event leaves your app.

``ZizkaDB(redact=["email", "iban"], redact_keys=["customer_name"])``:

- ``redact``: patterns replaced inside any string of ``data`` and ``metadata``
  with ``[REDACTED:<kind>]``: ``email``, ``phone``, ``card`` (Luhn-checked, so
  order numbers and timestamps are left alone), ``iban``, ``ipv4``.
- ``redact_keys``: field names whose values become ``[REDACTED]`` at any depth
  (case-insensitive). Common secret names (``password``, ``api_key``,
  ``authorization``...) are always included once redaction is on.

The same rules as the server's ``REDACT_PATTERNS`` / ``REDACT_KEYS``, so a
value redacted here is never sent, stored, hashed or indexed. The number of
values redacted is recorded as ``metadata.sdk_redacted``.
"""

from __future__ import annotations

import re
from typing import Any

# Ids often contain long digit groups. Phone and card match a whole UUID first
# (group 1), which is then left alone.
_UUID = r"(\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b)|"

PATTERNS: dict[str, re.Pattern] = {
    # The "@" part is optional so each run of address characters is read once.
    # Requiring it made long text without "@" take quadratic time; a match
    # without it is left alone (see Redactor._string).
    "email": re.compile(r"[A-Za-z0-9._%+-]+(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})?"),
    "phone": re.compile(_UUID + r"(?<![\w+])\+?\d[\d\s().-]{7,}\d(?!\w)"),
    "card": re.compile(_UUID + r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)"),
    "iban": re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}\b"),
    "ipv4": re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"),
}

SECRET_KEYS = frozenset({
    "password", "passwd", "pwd", "secret", "client_secret", "api_key", "apikey",
    "access_token", "refresh_token", "id_token", "auth_token", "authorization",
    "private_key", "secret_key", "session_token", "cookie", "set-cookie",
})

# Metadata the SDK and server rely on; never rewritten.
_KEEP_METADATA = frozenset({"agent_version", "subject_id", "sdk_redacted"})


def _luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _card_before_phone(patterns: list[str]) -> list[str]:
    """A card number also looks like a phone number, so check for cards first."""
    if "card" in patterns and "phone" in patterns:
        rest = [p for p in patterns if p != "card"]
        at = rest.index("phone")
        return [*rest[:at], "card", *rest[at:]]
    return patterns


class Redactor:
    def __init__(self, patterns: list[str] | None = None, keys: list[str] | None = None):
        unknown = [p for p in (patterns or []) if p.lower() not in PATTERNS]
        if unknown:
            raise ValueError(
                f"Unknown redact pattern(s): {', '.join(unknown)}. Use: {', '.join(PATTERNS)}"
            )
        self.patterns = _card_before_phone([p.lower() for p in (patterns or [])])
        extra = {k.strip().lower() for k in (keys or []) if k and k.strip()}
        self.enabled = bool(self.patterns or extra)
        self.keys = SECRET_KEYS | extra if self.enabled else frozenset()

    def _string(self, value: str, counter: list[int]) -> str:
        for kind in self.patterns:
            def repl(m: re.Match, kind: str = kind) -> str:
                if kind == "email" and not m.group(1):
                    return m.group(0)
                if kind in ("phone", "card") and m.group(1):
                    return m.group(0)
                if kind == "card" and not _luhn_ok(re.sub(r"\D", "", m.group(0))):
                    return m.group(0)
                counter[0] += 1
                return f"[REDACTED:{kind}]"

            value = PATTERNS[kind].sub(repl, value)
        return value

    def _walk(self, v: Any, counter: list[int]) -> Any:
        if isinstance(v, dict):
            out = {}
            for k, item in v.items():
                if isinstance(k, str) and k.lower() in self.keys and item not in (None, ""):
                    counter[0] += 1
                    out[k] = "[REDACTED]"
                else:
                    out[k] = self._walk(item, counter)
            return out
        if isinstance(v, (list, tuple)):
            return [self._walk(i, counter) for i in v]
        if isinstance(v, str) and self.patterns:
            return self._string(v, counter)
        return v

    def apply(self, data: Any, metadata: dict | None) -> tuple[Any, dict | None]:
        """Redacted copies of data and metadata (inputs are not modified)."""
        if not self.enabled:
            return data, metadata
        counter = [0]
        data = self._walk(data, counter)
        if metadata:
            kept = {k: metadata[k] for k in _KEEP_METADATA if k in metadata}
            rest = {k: v for k, v in metadata.items() if k not in _KEEP_METADATA}
            metadata = {**self._walk(rest, counter), **kept}
        if counter[0]:
            metadata = {**(metadata or {}), "sdk_redacted": counter[0]}
        return data, metadata
