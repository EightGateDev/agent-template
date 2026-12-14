#!/usr/bin/env python3
"""
Stripe API client — monitor the user's OWN Stripe account + (confirm-gated) refunds /
subscription cancellation.

DEFAULT READ-ONLY. The two money-moving commands (refund, cancel) DO NOTHING unless you
pass --yes — without it they only PRINT what they would do. This enforces the owner-consent
rule: the agent must get explicit confirmation before moving money.

Commands:
  balance                            → available + pending balance
  payments [--days N] [--limit N]    → recent charges (amount, status, description)
  subscriptions [--all]              → subscriptions (active by default; --all = any status)
  invoices [--limit N]               → recent invoices
  refund <charge|pi_…> [--amount <cents>] --yes   → refund a charge/payment (needs --yes)
  cancel <sub_…> [--at-period-end] --yes          → cancel a recurring sub (needs --yes)

Auth: the CLIENT's own **Restricted API key** (rk_live_…), scoped minimally. See SETUP.md.
  env STRIPE_API_KEY  (or ~/.claude/channels/telegram/.env → STRIPE_API_KEY)
Docs: https://docs.stripe.com/api   (amounts are in the currency's minor unit, e.g. cents)
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path

BASE_URL = "https://api.stripe.com/v1"


def load_key() -> str:
    key = os.environ.get("STRIPE_API_KEY", "").strip()
    if not key:
        env_path = Path.home() / ".claude/channels/telegram/.env"
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if line.startswith("STRIPE_API_KEY="):
                    key = line.split("=", 1)[1].strip()
                    break
    if not key:
        print("ERROR: STRIPE_API_KEY not set. The client provides their own Stripe Restricted "
              "API key (rk_live_…). See SETUP.md.", file=sys.stderr)
        sys.exit(1)
    return key


def api(method: str, path: str, key: str, params: dict | None = None, idem: str | None = None):
    url = BASE_URL + path
    data = None
    headers = {"Authorization": f"Bearer {key}"}
    if method == "GET" and params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    elif method in ("POST", "DELETE") and params:
        data = urllib.parse.urlencode(params, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if idem:
        headers["Idempotency-Key"] = idem
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            msg = json.loads(body).get("error", {}).get("message", body)
        except Exception:
            msg = body
        print(f"ERROR {e.code}: {msg[:300]}", file=sys.stderr)
        sys.exit(1)


def money(cents, currency="usd") -> str:
    sym = {"usd": "$", "eur": "€", "gbp": "£", "uah": "₴"}.get((currency or "").lower())
    cents = cents or 0
    return f"{sym}{cents/100:,.2f}" if sym else f"{cents/100:,.2f} {(currency or '').upper()}"


def cmd_balance(key):
    b = api("GET", "/balance", key)
    print("Balance:")
    for kind in ("available", "pending"):
        for entry in b.get(kind, []):
            print(f"  {kind:<10} {money(entry.get('amount', 0), entry.get('currency'))}")


def cmd_payments(key, days, limit):
    params = {"limit": limit}
    if days:
        params["created[gte]"] = int(time.time()) - days * 86400
    data = api("GET", "/charges", key, params).get("data", [])
    if not data:
        print("No charges in this period.")
        return
    print(f"Recent charges ({len(data)}):")
    for c in data:
        ts = time.strftime("%Y-%m-%d %H:%M", time.gmtime(c.get("created", 0)))
        refunded = " REFUNDED" if c.get("refunded") else ""
        desc = (c.get("description") or (c.get("billing_details") or {}).get("name") or "")[:32]
        print(f"  {ts}  {money(c.get('amount', 0), c.get('currency')):>12}  {c.get('status',''):<9}{refunded}  {desc}  {c.get('id')}")


def cmd_subscriptions(key, show_all):
    params = {"limit": 50, "status": "all" if show_all else "active"}
    data = api("GET", "/subscriptions", key, params).get("data", [])
    if not data:
        print("No subscriptions.")
        return
    print(f"Subscriptions ({len(data)}):")
    for s in data:
        end = time.strftime("%Y-%m-%d", time.gmtime(s.get("current_period_end", 0)))
        item = ((s.get("items") or {}).get("data") or [{}])[0]
        price = item.get("price") or {}
        interval = (price.get("recurring") or {}).get("interval", "?")
        cap = " ⏳cancel@period-end" if s.get("cancel_at_period_end") else ""
        print(f"  {s.get('id')}  {s.get('status',''):<10} {money(price.get('unit_amount', 0), price.get('currency')):>10}/{interval}  renews {end}{cap}")


def cmd_invoices(key, limit):
    data = api("GET", "/invoices", key, {"limit": limit}).get("data", [])
    if not data:
        print("No invoices.")
        return
    print(f"Recent invoices ({len(data)}):")
    for inv in data:
        ts = time.strftime("%Y-%m-%d", time.gmtime(inv.get("created", 0)))
        print(f"  {ts}  {money(inv.get('amount_due', 0), inv.get('currency')):>12}  {inv.get('status',''):<10} {inv.get('id')}")


def cmd_refund(key, target, amount, yes):
    params = {"payment_intent": target} if target.startswith("pi_") else {"charge": target}
    if amount:
        params["amount"] = amount
    if not yes:
        print(f"[DRY] Would refund {target}" + (f" — {money(amount)}" if amount else " (full amount)"))
        print("      Re-run with --yes to execute. (owner confirmation required to move money)")
        return
    res = api("POST", "/refunds", key, params, idem=f"agent-refund-{target}-{amount or 'full'}")
    print(f"[+] Refund {res.get('status', '?')}: {res.get('id', '')}  {money(res.get('amount', 0), res.get('currency'))}")


def cmd_cancel(key, sub_id, at_period_end, yes):
    if not yes:
        print(f"[DRY] Would cancel subscription {sub_id} " + ("at period end." if at_period_end else "IMMEDIATELY."))
        print("      Re-run with --yes to execute. (owner confirmation required)")
        return
    if at_period_end:
        res = api("POST", f"/subscriptions/{sub_id}", key, {"cancel_at_period_end": "true"}, idem=f"agent-cancelend-{sub_id}")
        print(f"[+] Subscription {res.get('id', sub_id)} will cancel at period end.")
    else:
        res = api("DELETE", f"/subscriptions/{sub_id}", key, idem=f"agent-cancel-{sub_id}")
        print(f"[+] Subscription {res.get('id', sub_id)} canceled ({res.get('status', '')}).")


def main():
    p = argparse.ArgumentParser(description="Stripe client (read + confirm-gated refund/cancel)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("balance", help="Available + pending balance")
    pp = sub.add_parser("payments", help="Recent charges")
    pp.add_argument("--days", type=int, default=30)
    pp.add_argument("--limit", type=int, default=20)
    psu = sub.add_parser("subscriptions", help="List subscriptions")
    psu.add_argument("--all", action="store_true", dest="show_all", help="Any status (default: active)")
    pin = sub.add_parser("invoices", help="Recent invoices")
    pin.add_argument("--limit", type=int, default=15)
    pr = sub.add_parser("refund", help="Refund a charge/payment (needs --yes)")
    pr.add_argument("target", help="ch_… charge id or pi_… payment_intent id")
    pr.add_argument("--amount", type=int, help="Partial amount in minor units (cents); omit = full")
    pr.add_argument("--yes", action="store_true", help="Actually execute (else dry-run)")
    pc = sub.add_parser("cancel", help="Cancel a subscription (needs --yes)")
    pc.add_argument("sub_id")
    pc.add_argument("--at-period-end", action="store_true", dest="at_period_end")
    pc.add_argument("--yes", action="store_true", help="Actually execute (else dry-run)")

    args = p.parse_args()
    key = load_key()
    if args.cmd == "balance":
        cmd_balance(key)
    elif args.cmd == "payments":
        cmd_payments(key, args.days, args.limit)
    elif args.cmd == "subscriptions":
        cmd_subscriptions(key, args.show_all)
    elif args.cmd == "invoices":
        cmd_invoices(key, args.limit)
    elif args.cmd == "refund":
        cmd_refund(key, args.target, args.amount, args.yes)
    elif args.cmd == "cancel":
        cmd_cancel(key, args.sub_id, args.at_period_end, args.yes)


if __name__ == "__main__":
    main()
