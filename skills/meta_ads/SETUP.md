# Meta Ads — setup protocol (official Meta Ads MCP, OAuth)

Connect your Facebook/Instagram **advertising** to the agent through Meta's OFFICIAL
Ads MCP connector (`https://mcp.facebook.com/ads`). Read + write (manage campaigns), or
**read-only** when the box was wired with `--read-only` — the financial/billing tier is never
requested. There is **nothing to register** and **no token to paste**: auth is
Meta Business OAuth, done entirely over **Telegram**.

## First: `status` — the two lines the agent branches on

```
STATE=NOT_WIRED | NEEDS_AUTH | AUTH_PENDING | CONNECTED
MODE=read | read-write
```

`NEEDS_AUTH` = wired, the owner has not clicked through Meta's consent yet → run the flow
below. `AUTH_PENDING` = the link is out, waiting for the address back. `CONNECTED` = the
OAuth token is stored (a restart loads the tools). `MODE` decides which consent tier the
owner is asked for (step 3).

## What the owner experiences (all in Telegram — never a terminal)

1. Owner asks the agent to connect Meta Ads / their advertising.
2. The agent sends a **Facebook authorization link**.
3. Owner opens it → signs into **their** Facebook → selects which **ad accounts + Page(s)** to
   expose and picks the access tier Meta offers on that screen:
   - `MODE=read-write` → **Read-Write** (NOT the financial/billing option).
   - `MODE=read` → **Read** (view only) — NOT Read-Write, NOT financial.
4. The browser then shows a **"can't reach this page / localhost" error — this is normal.**
   The owner copies the **full address from the browser's address bar** and sends it back to
   the agent in Telegram.
5. The agent confirms ✅ and restarts; after a moment it can see (and, in read-write, manage) the ads.

## How the agent wires it (reference — the agent runs these, not the owner)

```bash
python skills/meta_ads/meta_ads_connect.py status          # STATE= / MODE= — always first
python skills/meta_ads/meta_ads_connect.py wire            # once: register connector + allow-rule
python skills/meta_ads/meta_ads_connect.py wire --read-only   # …or: same + deny every write tool
python skills/meta_ads/meta_ads_connect.py auth-begin      # -> prints the FB auth URL (agent sends it)
# owner pastes the address-bar URL back in Telegram, then:
python skills/meta_ads/meta_ads_connect.py auth-complete "<url-from-owner>"
```

## Read-only mode (`wire --read-only`)

For an owner who wants to SEE the ads — spend, results, campaign and ad state — and never
have the agent touch them. Three layers, each enough on its own:

1. **Meta's consent tier.** The owner picks **Read** on the consent screen; the server then
   never issues the write tools at all.
2. **Claude Code deny rules.** `wire --read-only` writes `permissions.deny` for every write
   tool of the connector (`ads_create_*`, `ads_update_*`, `ads_delete_*`, `ads_activate_*`,
   `ads_boost_*`, creatives, catalogs, experiments, pixel config — checked against the 96-tool
   catalogue). Deny rules hold in bypass-permissions mode, and a denied tool is removed
   from the model's context — the agent cannot even see them.
3. **The persona** reads `MODE=read` from `status` and does not offer changes.

The mode is not stored anywhere else: it *is* the deny rules. `wire` without a flag keeps the
mode already on the box; `wire --read-write` lifts the rules (re-authorize with the Read-Write
tier for writes to actually work); `disconnect` removes everything.
Then **restart the agent** so Claude Code loads the
authorized `mcp__meta-ads__*` tools. Verify: ask «покажи мої рекламні акаунти».

The interactive `claude mcp login` is held alive between the two Telegram turns inside a detached
tmux session (`meta_ads_oauth`); `auth-begin` scrapes the URL and `auth-complete` feeds the
callback URL back in. tmux is already present (the agent runs in it) — no extra dependency.

## Use (after connect)

The agent calls the Meta Ads MCP tools directly: list ad accounts, pull insights/spend, review
campaigns; and create / edit / pause / activate campaigns, ad sets, ads and budgets.

## Rules & limits

- **Writes need the owner's confirmation each time** (they move real ad spend). Meta also creates
  new campaigns/ad sets/ads **PAUSED** — they stay paused until the owner says to go live.
- **No billing/financial actions** — that scope tier is never requested.
- The callback URL the owner pastes contains a **one-time code** — the agent never echoes or logs it.
- Re-auth: if Meta later invalidates access, the agent just repeats the link flow (steps 2–5).
- Organic FB/IG posting is NOT this connector (ads only) — that is the `instagram` skill.
- Only Meta's official connector is used; no third-party ad tools, no browser automation.

## The one thing that bites: the needs-auth cache

`wire` registers an HTTP MCP server that is **not yet authorized**. Claude Code records that in
`~/.claude/mcp-needs-auth-cache.json`, and an entry there without an `id` leaves the whole
MCP/channel init pending on the next start — **the channel plugins never spawn and the agent
goes silent on Telegram.** `wire` + a restart can take the Telegram bridge down until the file is deleted; the poller
comes back within seconds.

`wire`, `auth-complete` and `disconnect` now delete that cache themselves (it is only a cache —
the next start re-probes). If an agent ever goes quiet right after a Meta Ads connect, check
that file first:

```bash
cat  $HOME/.claude/mcp-needs-auth-cache.json     # meta-ads present without an "id"?
rm   $HOME/.claude/mcp-needs-auth-cache.json     # then restart
```
