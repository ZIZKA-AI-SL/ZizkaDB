"""A throwaway RFC 3161 Time-Stamping Authority made with the openssl CLI.

Tests use it to get real, signed TimeStampResp tokens without the network.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from services.timestamping import Timestamp, build_request, parse_response

_CONF = """
[ tsa ]
default_tsa = tsa_config
[ tsa_config ]
dir = {dir}
serial = $dir/serial
signer_cert = $dir/tsa.crt
certs = $dir/ca.crt
signer_key = $dir/tsa.key
signer_digest = sha256
default_policy = 1.2.3.4.1
digests = sha256
accuracy = secs:1
ordering = no
tsa_name = no
ess_cert_id_chain = no
ess_cert_id_alg = sha256
[ v3_tsa ]
basicConstraints = CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, timeStamping
"""


def openssl_available() -> bool:
    return shutil.which("openssl") is not None


class LocalTsa:
    def __init__(self, directory: Path):
        self.dir = directory
        d = str(directory)
        (directory / "tsa.cnf").write_text(_CONF.format(dir=d))
        (directory / "serial").write_text("01\n")
        run = lambda *a: subprocess.run(["openssl", *a], check=True, capture_output=True, cwd=d)  # noqa: E731
        run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt",
            "-days", "2", "-subj", "/CN=Test TSA CA")
        run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "tsa.key", "-out", "tsa.csr",
            "-subj", "/CN=Test TSA")
        run("x509", "-req", "-in", "tsa.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial",
            "-out", "tsa.crt", "-days", "2", "-extfile", "tsa.cnf", "-extensions", "v3_tsa")
        self.ca = directory / "ca.crt"

    def reply(self, request: bytes) -> bytes:
        (self.dir / "req.tsq").write_bytes(request)
        subprocess.run(
            ["openssl", "ts", "-reply", "-config", "tsa.cnf", "-queryfile", "req.tsq",
             "-out", "resp.tsr"],
            check=True, capture_output=True, cwd=str(self.dir),
        )
        return (self.dir / "resp.tsr").read_bytes()

    async def stamp(self, digest: bytes, url: str) -> Timestamp:
        """Drop-in for services.timestamping.request_timestamp."""
        nonce = 424242
        return parse_response(self.reply(build_request(digest, nonce)), digest, nonce)

    def openssl_verify(self, digest_hex: str, token_path: Path) -> bool:
        r = subprocess.run(
            ["openssl", "ts", "-verify", "-digest", digest_hex, "-in", str(token_path),
             "-CAfile", str(self.ca), "-untrusted", str(self.dir / "tsa.crt")],
            capture_output=True, text=True,
        )
        return r.returncode == 0 and "Verification: OK" in r.stdout
