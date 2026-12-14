"""Той самий SCA-потік, але через справжній HTTP і справжній ключ.

Мок `_raw_get` доводить, що ми ПЕРЕДАЄМО заголовки. Він не доводить, що ми їх
ВИТЯГУЄМО: `x-2fa-approval` приходить у 403, а 403 в urllib — це виняток, у якого
тіло вже прочитане й заголовки лежать в іншому місці. Цей тест піднімає localhost-Wise,
який відповідає 403 з одноразовим токеном, перевіряє наш RSA-підпис справжньою
арифметикою над модулем ключа — і лише тоді віддає виписку.
"""
import base64
import hashlib
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import wise_client as wc
import wise_sign

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None,
                                reason="ensure_keypair shells out to openssl")

OTT = "one-time-token-abc123"
PAYLOAD = {"transactions": []}
E = 65537


def _expected_em(message: bytes, n: int) -> bytes:
    k = (n.bit_length() + 7) // 8
    t = wise_sign._SHA256_DIGESTINFO + hashlib.sha256(message).digest()
    return b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t


class _Wise(BaseHTTPRequestHandler):
    modulus = 0
    seen: list = []

    def do_GET(self):                                     # noqa: N802 (stdlib name)
        # self.headers is an email.Message: .get() is case-insensitive, .keys() is not.
        _Wise.seen.append((self.path, self.headers))
        sig = self.headers.get("X-Signature")
        approval = self.headers.get("x-2fa-approval")
        ok = False
        if sig:
            k = (_Wise.modulus.bit_length() + 7) // 8
            recovered = pow(int.from_bytes(base64.b64decode(sig), "big"), E, _Wise.modulus)
            ok = (approval == OTT
                  and recovered.to_bytes(k, "big") == _expected_em(OTT.encode("ascii"),
                                                                   _Wise.modulus))
        if not ok:
            # Wise answers a BAD signature the same way it answers no signature: another
            # 403 carrying a fresh one-time token. Anything that retries on the header
            # rather than counting attempts loops here forever.
            self.send_response(403)
            self.send_header("x-2fa-approval-result", "REJECTED")
            self.send_header("x-2fa-approval", OTT)
            self.end_headers()
            self.wfile.write(b'{"error":"SCA required"}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(PAYLOAD).encode())

    def log_message(self, *a):                            # keep pytest output clean
        pass


@pytest.fixture
def fake_wise(tmp_path, monkeypatch):
    priv, _pub = wise_sign.ensure_keypair(tmp_path / "wise")
    n, _d = wise_sign.load_private_key(priv.read_text())
    _Wise.modulus, _Wise.seen = n, []
    srv = HTTPServer(("127.0.0.1", 0), _Wise)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(wc, "BASE_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setattr(wc, "load_token", lambda: "tok")
    monkeypatch.setenv("WISE_KEY_DIR", str(tmp_path / "wise"))
    try:
        yield srv
    finally:
        srv.shutdown()


def test_the_whole_sca_handshake_works_over_http(fake_wise):
    out = wc._get("/v1/profiles/111/balance-statements/9001/statement.json",
                  {"currency": "EUR"})
    assert out == PAYLOAD
    assert len(_Wise.seen) == 2
    first, second = _Wise.seen
    assert first[0] == second[0], "the retry must repeat the IDENTICAL request"
    assert first[1].get("X-Signature") is None
    assert second[1].get("x-2fa-approval") == OTT
    assert second[1].get("Authorization") == "Bearer tok"


def test_urllib_retitles_our_header_names_and_that_is_fine(fake_wise):
    """Documented, because it will look like the bug during the first live run:
    urllib rewrites every header name with .title(), so `x-2fa-approval` leaves this
    box as `X-2Fa-Approval`. HTTP/1.1 field names are case-insensitive (RFC 9110 §5.1)
    and the server above — like Wise's — matches case-insensitively, so the handshake
    works. Nothing to fix; something to recognise."""
    wc._get("/v1/profiles/111/balance-statements/9001/statement.json")
    sent = list(_Wise.seen[1][1].keys())
    assert "X-2Fa-Approval" in sent and "X-Signature" in sent
    assert "x-2fa-approval" not in sent


def test_a_wrong_key_is_reported_not_looped(fake_wise, tmp_path):
    """Wise challenges again when the signature does not match the key it holds. That
    must surface as SCA_REQUIRED, not as a retry storm or a bare exception."""
    other, _ = wise_sign.ensure_keypair(tmp_path / "other")
    monkey = other.read_text()
    original = wc.private_key_pem
    wc.private_key_pem = lambda: monkey
    try:
        with pytest.raises(wc.WiseError) as ei:
            wc._get("/v1/profiles/111/balance-statements/9001/statement.json")
    finally:
        wc.private_key_pem = original
    assert ei.value.code == "SCA_REQUIRED"
    assert len(_Wise.seen) == 2, "one signed retry, never a loop"


def test_no_private_key_on_the_box_is_a_named_error(fake_wise, tmp_path, monkeypatch):
    monkeypatch.setenv("WISE_KEY_DIR", str(tmp_path / "empty"))
    with pytest.raises(wc.WiseError) as ei:
        wc._get("/v1/profiles/111/balance-statements/9001/statement.json")
    assert ei.value.code == "SCA_REQUIRED"
    assert "keygen" in ei.value.message
