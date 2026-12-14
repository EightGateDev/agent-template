"""Human-readable detail from urllib HTTPError bodies.

APIs answer 4xx/429 with a JSON body whose ``message``/``error``/``detail`` explains the reason
(quota, billing, bad parameter) — surface it so the agent can relay the reason to the owner
instead of a bare "HTTP Error 429".
"""
import json


def http_err_detail(e) -> str:
    """``urllib.error.HTTPError`` → ``"HTTP 429: <message|body>"``."""
    try:
        body = e.read().decode("utf-8", errors="replace")
    except Exception:
        body = ""
    msg = ""
    if body:
        try:
            j = json.loads(body)
            # ElevenLabs/FastAPI put the reason in "detail": a 401 there is not always a bad
            # key — {"detail": {"status": "payment_issue", "message": ...}} means the account
            # has an unpaid invoice. Without this the agent would see only
            # "HTTP 401: Unauthorized" and could not tell the owner why.
            msg = j.get("message") or j.get("error") or ""
            if not msg and j.get("detail"):
                det = j["detail"]
                if isinstance(det, list):  # FastAPI validation errors
                    det = det[0] if det else ""
                if isinstance(det, dict):
                    status, text = det.get("status") or "", det.get("message") or det.get("msg") or ""
                    det = f"{status}: {text}" if status and text else text or status or det
                msg = det
            if isinstance(msg, dict):  # Google-style {"error": {"message": ...}}
                msg = msg.get("message") or json.dumps(msg, ensure_ascii=False)[:200]
        except Exception:
            msg = body[:300]
    return f"HTTP {e.code}: {msg or getattr(e, 'reason', '')}"
