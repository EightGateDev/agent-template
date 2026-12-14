#!/usr/bin/env python3
"""
LinkedIn client — POST to the connected member's profile (post-only).

Commands:
  post "<text>" [--visibility PUBLIC|CONNECTIONS]   → publish a text post
  whoami                                            → show the connected author URN

Scope: w_member_social. Uses the UGC Posts API (v2/ugcPosts). DMs / feed reading / connections /
analytics are LinkedIn partner-only and are NOT supported here. Auth via linkedin_auth.py.
See SETUP.md.
"""
import argparse
import json
import sys
import urllib.request
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from linkedin_auth import get_access_token, load_tokens  # noqa: E402

UGC_URL = "https://api.linkedin.com/v2/ugcPosts"


def cmd_post(text: str, visibility: str) -> None:
    token = get_access_token()
    author = load_tokens().get("author", "")
    if not author:
        print("ERROR: no author URN stored. Re-run linkedin_auth.py exchange (needs openid+profile scope).",
              file=sys.stderr)
        sys.exit(1)
    body = {
        "author": author,
        "lifecycleState": "PUBLISHED",
        "specificContent": {
            "com.linkedin.ugc.ShareContent": {
                "shareCommentary": {"text": text},
                "shareMediaCategory": "NONE",
            }
        },
        "visibility": {"com.linkedin.ugc.MemberNetworkVisibility": visibility},
    }
    req = urllib.request.Request(UGC_URL, data=json.dumps(body).encode(), method="POST")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Restli-Protocol-Version", "2.0.0")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            pid = r.headers.get("x-restli-id") or r.headers.get("X-RestLi-Id") or ""
            print(f"[+] Posted as {author}. id: {pid or '(check profile)'}")
    except urllib.error.HTTPError as e:
        print(f"ERROR {e.code}: {e.read().decode()[:400]}", file=sys.stderr)
        sys.exit(1)


def cmd_whoami() -> None:
    a = load_tokens().get("author", "")
    print(a or "(not connected — run linkedin_auth.py url + exchange)")


def main():
    p = argparse.ArgumentParser(description="LinkedIn post-only client")
    sub = p.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("post", help="Publish a text post")
    pp.add_argument("text")
    pp.add_argument("--visibility", choices=["PUBLIC", "CONNECTIONS"], default="PUBLIC")
    sub.add_parser("whoami", help="Show the connected author URN")
    args = p.parse_args()
    if args.cmd == "post":
        cmd_post(args.text, args.visibility)
    elif args.cmd == "whoami":
        cmd_whoami()


if __name__ == "__main__":
    main()
