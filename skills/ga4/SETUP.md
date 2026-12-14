# GA4 — setup (your own service account)

Reads your Google Analytics 4 property through the Analytics Data API v1beta:
traffic channels, on-site behaviour, demographics.

**gog cannot do this.** `gog auth add --services` has no `analytics` entry, so a gog
token is Workspace-only and can never carry `analytics.readonly`. Do not try to
"enable the Analytics API for the gog OAuth client" — after enabling it the same call
just returns 403 on scope. Auth here is a **service account** that you create yourself.

## Step 0 — always check the state first

```bash
python skills/ga4/ga4_client.py status
```

Branch on the `STATE=` line. Never infer the cause from a 403 body: a bad key and a
missing access grant look identical from the outside.

| STATE | What it means | What to do |
|---|---|---|
| `ok` | property readable | read the data |
| `no_key` | no service-account JSON found | Step 1 |
| `bad_key` | key rejected at token exchange (deleted/disabled in Cloud) | Step 1, create a new key |
| `no_property` | no/wrong property id | Step 2 |
| `no_access` | key fine, service account not on the property | Step 3 |
| `api_disabled` | Analytics Data API is off in the service account's Cloud project | enable it (Step 1) |
| `transient` | 429/5xx from Google | retry later |

## Step 1 — create the service account (once)

1. Google Cloud Console → create/select a project.
2. APIs & Services → Library → enable **Google Analytics Data API**
   (`analyticsdata.googleapis.com`).
3. IAM & Admin → Service Accounts → Create. Give it **no IAM roles** (GA4 access is
   granted inside Analytics, not in Cloud IAM).
4. Keys → Add key → JSON. Save the file as `~/.config/ga-reader.json`
   (`chmod 600`) or point `GA4_KEY_FILE` at it. Never commit it or paste it anywhere.

The service-account email (`client_email` in that JSON) looks like
`name@your-project.iam.gserviceaccount.com`.

## Step 2 — the property id

analytics.google.com → Admin (gear, bottom left) → Property column → Property Settings →
**PROPERTY ID**, a number of about 9 digits. Not the `G-XXXXXXX` measurement id.

```bash
mkdir -p ~/.config && printf '{"property_id": "123456789"}\n' > ~/.config/ga4.json
chmod 600 ~/.config/ga4.json
```

(or set `GA4_PROPERTY_ID` in `.env`, or pass `--property`).

## Step 3 — add the service account to the property

Only a property admin can do this; a service account cannot grant itself access.

1. analytics.google.com, pick the property, Admin (gear).
2. Property column → **Property Access Management**.
3. Blue `+` → Add users.
4. Paste the service-account email from Step 1.
5. Untick "Notify new users by email" (it is a technical account).
6. Role **Viewer**. Do not tick "No cost metrics" / "No revenue metrics" — they hide
   money data.
7. Add.

Then:

```bash
python skills/ga4/ga4_client.py status          # expect STATE=ok
python skills/ga4/ga4_client.py channels --days 28
```

## Reading it

```bash
python skills/ga4/ga4_client.py channels --days 28      # where sessions came from
python skills/ga4/ga4_client.py behaviour --days 28     # top pages: views + engagement
python skills/ga4/ga4_client.py demographics --days 90  # age / gender
python skills/ga4/ga4_client.py report --metrics activeUsers,sessions \
    --dimensions country,deviceCategory --days 30 --json
```

`report` takes any GA4 metric/dimension name (`sessionSource`, `landingPage`, `city`,
`itemName`, `purchaseRevenue`, ...).

## Trap that looks like a bug and is not

`demographics` can return **EMPTY with a 200**. Age and gender need **Google Signals**,
which is off by default: GA → Admin → Data collection and modification → Data
collection → Google signals data collection → turn on. Empty is an answer, not an error.

## Never

- Never paste the key file or its contents anywhere; share only the `…iam.gserviceaccount.com` address.
- Never claim analytics are connected before `status` says `STATE=ok`.
