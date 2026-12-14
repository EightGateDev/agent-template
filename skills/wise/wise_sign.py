#!/usr/bin/env python3
"""RSASSA-PKCS1-v1_5 (SHA-256) on the standard library, for the Wise SCA challenge.

`cryptography` is a builder-worker dependency and is NOT in the agent template's
requirements, so it is not on the box. Rather than add a compiled dependency for 45
lines of arithmetic, we do the arithmetic — and verify it against openssl in the tests
instead of against ourselves.

Wise's own sample uses `rsa.PrivateKey.load_pkcs1`, which only reads PKCS#1. OpenSSL 3
`genrsa` emits PKCS#8, so the sample breaks on any modern box; this loader reads both.
The tests generate BOTH encodings explicitly rather than trusting whatever the local
`genrsa` happens to emit — otherwise the PKCS#1 branch goes untested on an OpenSSL 3
box and the PKCS#8 branch goes untested on an OpenSSL 1 box.

Key GENERATION is the one thing here we do not reimplement: it shells out to openssl,
which is present on practically every Linux/macOS box. Signing is what has to be dependency-free,
because it runs on every statement call.
"""
from __future__ import annotations

import base64
import hashlib
import os
import subprocess
from pathlib import Path

KEY_BITS = 2048

# DER DigestInfo prefix for SHA-256 (RFC 8017, §9.2 notes).
_SHA256_DIGESTINFO = bytes([
    0x30, 0x31, 0x30, 0x0d, 0x06, 0x09, 0x60, 0x86, 0x48, 0x01, 0x65,
    0x03, 0x04, 0x02, 0x01, 0x05, 0x00, 0x04, 0x20,
])


class KeygenUnavailable(RuntimeError):
    """openssl is missing or refused — the agent must say that, not show a traceback."""


def _openssl(*args: str) -> None:
    try:
        subprocess.run(["openssl", *args], check=True, capture_output=True)
    except FileNotFoundError as e:
        raise KeygenUnavailable(
            "На боксі немає `openssl` — ключ для Wise згенерувати нічим. "
            "Встанови openssl або поклади готову пару в ~/.config/wise/."
        ) from e
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or b"").decode("utf-8", errors="replace").strip()[:300]
        raise KeygenUnavailable(f"openssl {' '.join(args)} впав: {detail}") from e


def _der_read(buf: bytes, i: int) -> tuple[int, bytes, int]:
    """Read one DER TLV at offset i → (tag, value, next_offset)."""
    tag = buf[i]
    i += 1
    n = buf[i]
    i += 1
    if n & 0x80:
        k = n & 0x7F
        n = int.from_bytes(buf[i:i + k], "big")
        i += k
    return tag, buf[i:i + n], i + n


def _der_ints(seq: bytes) -> list[int]:
    out, i = [], 0
    while i < len(seq):
        tag, val, i = _der_read(seq, i)
        if tag == 0x02:
            out.append(int.from_bytes(val, "big"))
    return out


def load_private_key(pem_text: str) -> tuple[int, int]:
    """(modulus, private exponent) from a PKCS#1 or PKCS#8 RSA private-key PEM."""
    if "ENCRYPTED PRIVATE KEY" in pem_text:
        raise ValueError(
            "ключ зашифрований паролем — Wise-підпис має працювати без людини; "
            "згенеруй пару без пароля (`wise_client.py keygen`)")
    body = "".join(l for l in pem_text.strip().splitlines() if not l.startswith("-----"))
    der = base64.b64decode(body)
    tag, seq, _ = _der_read(der, 0)
    if tag != 0x30:
        raise ValueError("not a DER SEQUENCE — is this really a private key PEM?")
    ints = _der_ints(seq)
    if len(ints) >= 9:                       # PKCS#1: version, n, e, d, p, q, …
        return ints[1], ints[3]
    i = 0                                     # PKCS#8 wraps PKCS#1 in an OCTET STRING
    while i < len(seq):
        tag, val, i = _der_read(seq, i)
        if tag == 0x04:
            _t, inner, _ = _der_read(val, 0)
            ints = _der_ints(inner)
            if len(ints) >= 9:
                return ints[1], ints[3]
    raise ValueError("unsupported RSA private key PEM")


def sign_sha256(message: bytes, pem_text: str) -> str:
    """base64(RSASSA-PKCS1-v1_5(SHA-256, message)) — the X-Signature header value."""
    n, d = load_private_key(pem_text)
    k = (n.bit_length() + 7) // 8
    t = _SHA256_DIGESTINFO + hashlib.sha256(message).digest()
    if k - len(t) - 3 < 8:                    # RFC 8017 §9.2 step 3
        raise ValueError("RSA key is too short to sign a SHA-256 digest")
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t   # EMSA-PKCS1-v1_5
    sig = pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")
    return base64.b64encode(sig).decode("ascii")


def ensure_keypair(dir_path) -> tuple[Path, str]:
    """(private key path, public key PEM). Generates the pair once, 600, on this box.

    The PRIVATE half never leaves the box  — this returns its PATH, not its
    bytes, so no caller can print it by accident. The PUBLIC half is not a secret and
    MUST be sent to the client in chat — otherwise onboarding deadlocks on the "keys
    never in chat" rule, which is about private keys.
    """
    d = Path(dir_path)
    d.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(d, 0o700)
    priv, pub = d / "private.pem", d / "public.pem"
    if not priv.exists():
        old = os.umask(0o077)
        try:
            _openssl("genrsa", "-out", str(priv), str(KEY_BITS))
        finally:
            os.umask(old)
    os.chmod(priv, 0o600)
    if not pub.exists():
        _openssl("rsa", "-pubout", "-in", str(priv), "-out", str(pub))
    return priv, pub.read_text(encoding="utf-8")
