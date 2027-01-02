"""Optional Ed25519 signing of events, agent-side.

Off unless enabled (ZizkaDB(sign_events=True) or ZIZKADB_SIGN_EVENTS=1). When on,
the SDK keeps a private key in ~/.zizkadb/agent_signing_key, registers the public
key with the server once per agent, and signs each event's content. The server
then rejects any event for that agent not signed by the matching key. The
private key never leaves the machine. Needs the `cryptography` package
(pip install "zizkadb-sdk[signing]").

The signed message must match the server byte-for-byte: a JSON of the event
content with sorted keys and no spaces (services/signing.py event_message).
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

_KEY_PATH = Path.home() / ".zizkadb" / "agent_signing_key"


def available() -> bool:
    try:
        import cryptography  # noqa: F401
        return True
    except ImportError:
        return False


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def event_message(
    *, agent: str, event: str, data: Any, parent_id: str | None,
    session_id: str | None, metadata: Any,
) -> bytes:
    """Must equal services/signing.py event_message on the server."""
    return b"zizkadb-event-v1\n" + _canonical({
        "agent": agent,
        "event": event,
        "data": data,
        "parent_id": parent_id,
        "session_id": session_id,
        "metadata": metadata,
    })


class Signer:
    """Holds the agent's Ed25519 private key and signs event content."""

    def __init__(self, private_key: Any) -> None:
        self._priv = private_key

    @classmethod
    def load_or_create(cls) -> "Signer":
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        raw: bytes | None = None
        try:
            if _KEY_PATH.exists():
                raw = base64.b64decode(_KEY_PATH.read_text().strip())
        except (OSError, ValueError):
            raw = None

        if raw and len(raw) == 32:
            priv = Ed25519PrivateKey.from_private_bytes(raw)
        else:
            priv = Ed25519PrivateKey.generate()
            raw = priv.private_bytes(
                serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                serialization.NoEncryption())
            try:
                _KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
                _KEY_PATH.write_text(base64.b64encode(raw).decode())
                _KEY_PATH.chmod(0o600)
            except OSError:
                pass  # fall back to an in-process key for this run
        return cls(priv)

    def public_key_b64(self) -> str:
        from cryptography.hazmat.primitives import serialization
        pub = self._priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return base64.b64encode(pub).decode()

    def sign_event(self, **content: Any) -> str:
        return base64.b64encode(self._priv.sign(event_message(**content))).decode()
