"""RSA-підпис на stdlib. Еталон — openssl, а не наша ж реалізація."""
import base64
import os
import shutil
import stat
import subprocess

import pytest
import wise_sign

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None,
                                reason="openssl is the oracle for this test")

P1_HEADER = "-----BEGIN RSA PRIVATE KEY-----"
P8_HEADER = "-----BEGIN PRIVATE KEY-----"


def _run(*args, check=True):
    return subprocess.run(["openssl", *args], check=check, capture_output=True)


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    """Both encodings, generated EXPLICITLY.

    A naive fixture trusts `genrsa` to emit PKCS#1 and derives PKCS#8 from it.
    OpenSSL 3 `genrsa` emits PKCS#8, so on any modern box that fixture tested PKCS#8
    twice and never touched the PKCS#1 branch — the branch that exists precisely
    because old boxes and old exports still produce it. Derive both, assert the
    headers, and the test is version-independent.
    """
    d = tmp_path_factory.mktemp("wisekeys")
    _run("genrsa", "-out", str(d / "private.pem"), "2048")
    _run("rsa", "-pubout", "-in", str(d / "private.pem"), "-out", str(d / "public.pem"))
    _run("pkcs8", "-topk8", "-nocrypt", "-in", str(d / "private.pem"),
         "-out", str(d / "private_p8.pem"))
    # -traditional is OpenSSL 3 only; on 1.x `rsa` already writes PKCS#1.
    if _run("rsa", "-traditional", "-in", str(d / "private.pem"),
            "-out", str(d / "private_p1.pem"), check=False).returncode != 0:
        _run("rsa", "-in", str(d / "private.pem"), "-out", str(d / "private_p1.pem"))
    return d


def _verify(keys, message: bytes, sig_b64: str) -> bool:
    (keys / "msg.txt").write_bytes(message)
    (keys / "sig.bin").write_bytes(base64.b64decode(sig_b64))
    r = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(keys / "public.pem"),
                        "-signature", str(keys / "sig.bin"), str(keys / "msg.txt")],
                       capture_output=True, text=True)
    return "Verified OK" in r.stdout


def test_signature_verifies_against_openssl(keys):
    pem = (keys / "private.pem").read_text()
    assert _verify(keys, b"one-time-token-abc123",
                   wise_sign.sign_sha256(b"one-time-token-abc123", pem))


def test_pkcs1_keys_work(keys):
    pem = (keys / "private_p1.pem").read_text()
    assert pem.startswith(P1_HEADER), "fixture failed to produce a PKCS#1 key"
    assert _verify(keys, b"one-time-token-abc123",
                   wise_sign.sign_sha256(b"one-time-token-abc123", pem))


def test_pkcs8_keys_work_too(keys):
    """OpenSSL 1.x genrsa emits PKCS#1; OpenSSL 3.x emits PKCS#8. Wise's own sample
    uses `rsa.PrivateKey.load_pkcs1`, which dies on every modern box."""
    pem = (keys / "private_p8.pem").read_text()
    assert pem.startswith(P8_HEADER), "fixture failed to produce a PKCS#8 key"
    assert _verify(keys, b"one-time-token-abc123",
                   wise_sign.sign_sha256(b"one-time-token-abc123", pem))


def test_both_encodings_load_the_same_key(keys):
    p1 = wise_sign.load_private_key((keys / "private_p1.pem").read_text())
    p8 = wise_sign.load_private_key((keys / "private_p8.pem").read_text())
    assert p1 == p8
    assert p1[0].bit_length() == 2048


def test_our_signature_is_byte_identical_to_openssls(keys):
    """RSASSA-PKCS1-v1_5 is deterministic, so 'equivalent' is not good enough — it
    must be the same bytes."""
    (keys / "msg.txt").write_bytes(b"one-time-token-abc123")
    _run("dgst", "-sha256", "-sign", str(keys / "private.pem"),
         "-out", str(keys / "ossl.bin"), str(keys / "msg.txt"))
    ours = base64.b64decode(wise_sign.sign_sha256(
        b"one-time-token-abc123", (keys / "private.pem").read_text()))
    assert ours == (keys / "ossl.bin").read_bytes()


def test_the_token_is_signed_as_ascii_bytes_not_as_its_hash(keys):
    pem = (keys / "private.pem").read_text()
    assert wise_sign.sign_sha256(b"abc", pem) != wise_sign.sign_sha256(b"abd", pem)


def test_an_encrypted_key_is_refused_with_a_readable_reason(keys):
    enc = keys / "private_enc.pem"
    _run("pkcs8", "-topk8", "-in", str(keys / "private.pem"), "-out", str(enc),
         "-passout", "pass:hunter2")
    with pytest.raises(ValueError) as ei:
        wise_sign.load_private_key(enc.read_text())
    assert "парол" in str(ei.value)


def test_garbage_is_not_mistaken_for_a_key():
    with pytest.raises(Exception):
        wise_sign.load_private_key("-----BEGIN PRIVATE KEY-----\nbm90IGEga2V5\n-----END-----")


def test_ensure_keypair_is_idempotent_and_600(tmp_path):
    priv, pub = wise_sign.ensure_keypair(tmp_path / "wise")
    assert pub.startswith("-----BEGIN PUBLIC KEY-----")
    priv2, pub2 = wise_sign.ensure_keypair(tmp_path / "wise")
    assert priv == priv2 and pub == pub2
    if os.name == "nt":
        # Windows has no POSIX mode bits: os.chmod only toggles the read-only flag and
        # os.stat reports 0o666. Assert what this OS can prove.
        pytest.skip("POSIX permissions are not representable on Windows")
    assert stat.S_IMODE(os.stat(priv).st_mode) == 0o600


def test_the_generated_pair_actually_signs(tmp_path):
    priv, _pub = wise_sign.ensure_keypair(tmp_path / "wise")
    sig = wise_sign.sign_sha256(b"ott", priv.read_text())
    assert base64.b64decode(sig) and len(base64.b64decode(sig)) == 256
