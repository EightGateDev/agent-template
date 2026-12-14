#!/usr/bin/env python3
"""
Garmin Connect auth via `garth`.

Garmin has NO consumer OAuth app — login is the client's own Garmin email+password.
The password is used ONCE to obtain garth session tokens (OAuth1 + OAuth2); it is
NOT stored. Only the resulting tokens are saved to ~/.config/garmin/.

Commands:
  login <email>   — log in. Password comes from env GARMIN_PASSWORD (transient,
                    never written to disk). If Garmin asks for MFA, the code is
                    read from ~/.config/garmin/mfa_code (the agent relays it from
                    the client).
  status          — show stored-session validity.

Requires: pip install garth
"""
import os
import sys
import time
from pathlib import Path

TOKENS_DIR = Path.home() / ".config" / "garmin"
MFA_FILE = TOKENS_DIR / "mfa_code"


def _need_garth():
    try:
        import garth
        return garth
    except ImportError:
        print("ERROR: garth not installed. Run: pip install garth", file=sys.stderr)
        sys.exit(3)


def _mfa_prompt():
    """Headless MFA: the agent asks the client for the code and writes it to MFA_FILE."""
    TOKENS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[*] MFA required. Ask the client for the code and write it to {MFA_FILE}", file=sys.stderr)
    for _ in range(180):  # wait up to ~3 min
        if MFA_FILE.exists():
            code = MFA_FILE.read_text().strip()
            if code:
                try:
                    MFA_FILE.unlink()
                except OSError:
                    pass
                return code
        time.sleep(1)
    raise RuntimeError("MFA code not provided in time")


def cmd_login(email: str) -> None:
    garth = _need_garth()
    password = os.environ.get("GARMIN_PASSWORD")
    if not password:
        print(
            "ERROR: set GARMIN_PASSWORD env with the client's Garmin password "
            "(used once to fetch tokens, never stored). See SETUP.md.",
            file=sys.stderr,
        )
        sys.exit(1)
    TOKENS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        garth.login(email, password, prompt_mfa=_mfa_prompt)
    except TypeError:
        # older garth without the prompt_mfa kwarg
        garth.login(email, password)
    garth.save(str(TOKENS_DIR))
    try:
        TOKENS_DIR.chmod(0o700)
    except OSError:
        pass
    name = getattr(garth.client, "username", None) or email
    print(f"[+] Garmin connected as {name}. Session tokens saved to {TOKENS_DIR}")


def cmd_status() -> None:
    garth = _need_garth()
    if not TOKENS_DIR.exists() or not any(TOKENS_DIR.glob("*oauth*")):
        print("[-] Not connected. Run: garmin_auth.py login <email>")
        return
    try:
        garth.resume(str(TOKENS_DIR))
        name = getattr(garth.client, "username", None) or "?"
        print(f"[+] Connected as {name}")
    except Exception as e:
        print(f"[-] Session invalid ({e}). Re-run: garmin_auth.py login <email>")


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: garmin_auth.py {login <email>|status}", file=sys.stderr)
        sys.exit(2)
    cmd = sys.argv[1]
    if cmd == "login":
        if len(sys.argv) < 3:
            print("usage: garmin_auth.py login <email>", file=sys.stderr)
            sys.exit(2)
        cmd_login(sys.argv[2])
    elif cmd == "status":
        cmd_status()
    else:
        print("usage: garmin_auth.py {login <email>|status}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
