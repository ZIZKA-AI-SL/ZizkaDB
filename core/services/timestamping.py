"""RFC 3161 trusted timestamps: build a request, read the answer (stdlib only).

A Time-Stamping Authority (TSA) signs "this hash existed at this time". We
send it only a SHA-256 digest, never event content. Server side we check the
answer is granted, that it stamps exactly our digest, and our nonce, and read
the time. The TSA's signature is checked by whoever verifies the evidence,
with ``openssl ts -verify`` and the TSA's CA certificate (see the evidence
pack's README); that check needs no trust in ZizkaDB.

Only the DER subset these two messages use is implemented: definite lengths,
low tag numbers.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timezone

# AlgorithmIdentifier for SHA-256 (OID 2.16.840.1.101.3.4.2.1, NULL parameters).
SHA256_ALGORITHM = bytes.fromhex("300d06096086480165030402010500")
TSA_TIMEOUT_SECONDS = 30


class TimestampError(Exception):
    pass


@dataclass(frozen=True)
class Timestamp:
    token: bytes          # the TimeStampResp as received (DER), what openssl verifies
    gen_time: datetime    # the TSA's time
    serial: int
    policy: str


# ── DER ────────────────────────────────────────────────────────────────────


def _len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    body = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(body)]) + body


def _tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _len(len(content)) + content


def _int(n: int) -> bytes:
    body = n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big", signed=True)
    return _tlv(0x02, body)


def _read(buf: bytes, off: int) -> tuple[int, int, int]:
    """(tag, content start, content end) of the element at ``off``."""
    if off + 2 > len(buf):
        raise TimestampError("truncated DER")
    tag = buf[off]
    if tag & 0x1F == 0x1F:
        raise TimestampError("high tag numbers are not supported")
    first = buf[off + 1]
    off += 2
    if first < 0x80:
        length = first
    elif first == 0x80:
        raise TimestampError("indefinite lengths are not DER")
    else:
        n = first & 0x7F
        if n > 4 or off + n > len(buf):
            raise TimestampError("bad DER length")
        length = int.from_bytes(buf[off:off + n], "big")
        off += n
    end = off + length
    if end > len(buf):
        raise TimestampError("truncated DER")
    return tag, off, end


def _children(buf: bytes, start: int, end: int) -> list[tuple[int, int, int]]:
    """(tag, content start, content end) of each element in ``buf[start:end]``."""
    out, off = [], start
    while off < end:
        tag, s, e = _read(buf, off)
        out.append((tag, s, e))
        off = e
    return out


SHA256_OID = "2.16.840.1.101.3.4.2.1"


def _oid(body: bytes) -> str:
    first = body[0]
    parts = [first // 40 if first < 80 else 2, first % 40 if first < 80 else first - 80]
    value = 0
    for b in body[1:]:
        value = (value << 7) | (b & 0x7F)
        if not b & 0x80:
            parts.append(value)
            value = 0
    return ".".join(str(p) for p in parts)


# ── Request / response ─────────────────────────────────────────────────────


def build_request(digest: bytes, nonce: int) -> bytes:
    """TimeStampReq v1 for a SHA-256 digest, asking for the TSA's certificate."""
    if len(digest) != 32:
        raise ValueError("a SHA-256 digest is 32 bytes")
    imprint = _tlv(0x30, SHA256_ALGORITHM + _tlv(0x04, digest))
    return _tlv(0x30, _int(1) + imprint + _int(nonce) + _tlv(0x01, b"\xff"))


def parse_response(resp: bytes, digest: bytes, nonce: int | None) -> Timestamp:
    """Read a TimeStampResp; raises unless it is granted for ``digest`` (and ``nonce``)."""
    tag, s, e = _read(resp, 0)
    if tag != 0x30:
        raise TimestampError("not a TimeStampResp")
    parts = _children(resp, s, e)
    st_tag, st_s, st_e = parts[0]
    status_tag, ss, se = _children(resp, st_s, st_e)[0]
    status = int.from_bytes(resp[ss:se], "big", signed=True)
    if status not in (0, 1):  # granted, grantedWithMods
        raise TimestampError(f"the TSA refused the request (PKIStatus {status})")
    if len(parts) < 2:
        raise TimestampError("granted, but no timestamp token")
    tst = _tst_info(resp, parts[1])
    if tst["imprint"] != digest:
        raise TimestampError("the token stamps a different digest")
    if nonce is not None and tst["nonce"] != nonce:
        raise TimestampError("the token's nonce does not match the request")
    return Timestamp(token=resp, gen_time=tst["gen_time"], serial=tst["serial"], policy=tst["policy"])


def read_token(resp: bytes) -> dict:
    """The stamped digest, time, serial and policy of a stored TimeStampResp."""
    _, s, e = _read(resp, 0)
    parts = _children(resp, s, e)
    if len(parts) < 2:
        raise TimestampError("no timestamp token")
    return _tst_info(resp, parts[1])


def _tst_info(buf: bytes, content_info: tuple[int, int, int]) -> dict:
    # ContentInfo { contentType, [0] EXPLICIT SignedData }
    _, s, e = content_info
    ci = _children(buf, s, e)
    _, sd_s, sd_e = _children(buf, ci[1][1], ci[1][2])[0]
    # SignedData { version, digestAlgorithms, encapContentInfo, ... }
    signed = _children(buf, sd_s, sd_e)
    encap = _children(buf, signed[2][1], signed[2][2])
    if _oid(buf[encap[0][1]:encap[0][2]]) != "1.2.840.113549.1.9.16.1.4":
        raise TimestampError("the token does not contain TSTInfo")
    _, oct_s, oct_e = _children(buf, encap[1][1], encap[1][2])[0]
    _, t_s, t_e = _read(buf, oct_s)
    # TSTInfo { version, policy, messageImprint, serialNumber, genTime, [accuracy], [ordering], [nonce], ... }
    fields = _children(buf, t_s, t_e)
    imprint = _children(buf, fields[2][1], fields[2][2])
    # AlgorithmIdentifier { OID, parameters NULL or absent }
    alg_oid = _children(buf, imprint[0][1], imprint[0][2])[0]
    if _oid(buf[alg_oid[1]:alg_oid[2]]) != SHA256_OID:
        raise TimestampError("the token does not use SHA-256")
    gen_raw = buf[fields[4][1]:fields[4][2]].decode("ascii")
    nonce = None
    for tag, fs, fe in fields[5:]:
        if tag == 0x02:
            nonce = int.from_bytes(buf[fs:fe], "big", signed=True)
    return {
        "policy": _oid(buf[fields[1][1]:fields[1][2]]),
        "imprint": buf[imprint[1][1]:imprint[1][2]],
        "serial": int.from_bytes(buf[fields[3][1]:fields[3][2]], "big", signed=True),
        "gen_time": _generalized_time(gen_raw),
        "nonce": nonce,
    }


def _generalized_time(raw: str) -> datetime:
    if not raw.endswith("Z"):
        raise TimestampError("genTime must be UTC")
    main, _, frac = raw[:-1].partition(".")
    dt = datetime.strptime(main, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    if frac:
        dt = dt.replace(microsecond=int((frac + "000000")[:6]))
    return dt


# ── Network ────────────────────────────────────────────────────────────────


def tsa_url() -> str | None:
    """The TSA to use; unset means anchoring is off."""
    return (os.getenv("TSA_URL") or "").strip() or None


async def request_timestamp(digest: bytes, url: str) -> Timestamp:
    import secrets

    import httpx

    nonce = secrets.randbits(63)
    async with httpx.AsyncClient(timeout=TSA_TIMEOUT_SECONDS) as client:
        r = await client.post(
            url,
            content=build_request(digest, nonce),
            headers={"Content-Type": "application/timestamp-query"},
        )
    if r.status_code != 200:
        raise TimestampError(f"the TSA answered HTTP {r.status_code}")
    return parse_response(r.content, digest, nonce)
