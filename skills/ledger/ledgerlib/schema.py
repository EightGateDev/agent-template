"""Ledger DDL, applied through PRAGMA user_version.

Deliberate choices, each of which has a failure mode behind it:

* NO ``STRICT`` tables. The target is Ubuntu 22.04 → SQLite 3.37.2 and STRICT landed
  in 3.37.0. ``CHECK (typeof(col)='integer')`` gives the identical money guarantee
  on every version. (An INTEGER-affinity column stores 2.0 as 2, so the check only
  fires on a genuinely fractional value — which is exactly the bug we want to catch.)
* ``dedup_base`` + ``dedup_seq`` instead of one unique hash: "how many copies of this
  exact row do we already have?" must be a GROUP BY, not string surgery. See dedup.py.
* ``direction`` is GENERATED from the sign of amount_minor, so sign and direction can
  never disagree.
* ``fx_rates.rate_e8`` is an INTEGER: two runs of the same report must be byte-identical.
* No standalone index on ``dedup_base`` — UNIQUE(dedup_base, dedup_seq) already builds
  one whose leftmost prefix serves both the lookup and the GROUP BY.

Every migration string opens with BEGIN and closes with COMMIT (see db.migrate for why)
and uses IF NOT EXISTS everywhere, so a crash mid-script is fixed by re-running.
"""
from __future__ import annotations

_V1 = """
BEGIN;

CREATE TABLE IF NOT EXISTS currencies (
  code   TEXT PRIMARY KEY,
  num    INTEGER,
  scale  INTEGER NOT NULL CHECK (scale BETWEEN 0 AND 8),
  kind   TEXT NOT NULL CHECK (kind IN ('fiat','crypto')),
  symbol TEXT
);

CREATE TABLE IF NOT EXISTS categories (
  name   TEXT PRIMARY KEY,
  parent TEXT REFERENCES categories(name),
  kind   TEXT NOT NULL CHECK (kind IN ('income','expense','transfer')),
  scope  TEXT NOT NULL DEFAULT 'any' CHECK (scope IN ('any','personal','fop','company')),
  sort   INTEGER NOT NULL DEFAULT 100
);

CREATE TABLE IF NOT EXISTS merchants (
  id               INTEGER PRIMARY KEY,
  key              TEXT NOT NULL UNIQUE,
  display_name     TEXT,
  what_it_is       TEXT,
  default_category TEXT REFERENCES categories(name),
  ambiguous        INTEGER NOT NULL DEFAULT 0,
  client_rule      TEXT,
  source_urls      TEXT,
  mcc_hint         INTEGER,
  resolved_at      TEXT,
  created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS accounts (
  id             TEXT PRIMARY KEY,
  source         TEXT NOT NULL,
  external_id    TEXT NOT NULL,
  owner_scope    TEXT NOT NULL DEFAULT 'personal'
                 CHECK (owner_scope IN ('personal','fop','company')),
  title          TEXT NOT NULL,
  currency       TEXT NOT NULL REFERENCES currencies(code),
  iban           TEXT,
  masked_pan     TEXT,
  is_own         INTEGER NOT NULL DEFAULT 1,
  active         INTEGER NOT NULL DEFAULT 1,
  balance_minor  INTEGER CHECK (balance_minor IS NULL OR typeof(balance_minor)='integer'),
  balance_at     TEXT,
  last_synced_at TEXT,
  created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  UNIQUE (source, external_id)
);

CREATE TABLE IF NOT EXISTS import_batches (
  id              TEXT PRIMARY KEY,
  file_name       TEXT,
  file_sha256     TEXT,
  profile         TEXT NOT NULL,
  engine          TEXT,
  account_id      TEXT REFERENCES accounts(id),
  period_from     TEXT,
  period_to       TEXT,
  parsed_count    INTEGER NOT NULL DEFAULT 0,
  inserted_count  INTEGER NOT NULL DEFAULT 0,
  duplicate_count INTEGER NOT NULL DEFAULT 0,
  status          TEXT NOT NULL CHECK (status IN ('preview','committed','undone','failed')),
  created_at      TEXT NOT NULL,
  committed_at    TEXT
);

CREATE TABLE IF NOT EXISTS tx (
  id                  INTEGER PRIMARY KEY,
  dedup_base          TEXT NOT NULL,
  dedup_seq           INTEGER NOT NULL DEFAULT 0,
  source              TEXT NOT NULL,
  source_family       TEXT NOT NULL,
  external_id         TEXT,
  account_id          TEXT NOT NULL REFERENCES accounts(id),
  booked_at           TEXT NOT NULL,
  booked_on           TEXT NOT NULL,
  amount_minor        INTEGER NOT NULL CHECK (typeof(amount_minor)='integer'),
  currency            TEXT NOT NULL REFERENCES currencies(code),
  amount_base_minor   INTEGER CHECK (amount_base_minor IS NULL OR typeof(amount_base_minor)='integer'),
  base_currency       TEXT REFERENCES currencies(code),
  fx_rate_e8          INTEGER CHECK (fx_rate_e8 IS NULL OR typeof(fx_rate_e8)='integer'),
  fx_rate_day         TEXT,
  fx_source           TEXT NOT NULL DEFAULT 'none'
                      CHECK (fx_source IN ('same','nbu','implied','binance','none')),
  direction           TEXT GENERATED ALWAYS AS
                      (CASE WHEN amount_minor < 0 THEN 'out' ELSE 'in' END) VIRTUAL,
  op_amount_minor     INTEGER,
  op_currency         TEXT,
  commission_minor    INTEGER NOT NULL DEFAULT 0,
  cashback_minor      INTEGER NOT NULL DEFAULT 0,
  balance_after_minor INTEGER,
  counterparty_raw    TEXT NOT NULL DEFAULT '',
  counterparty_clean  TEXT,
  counterparty_iban   TEXT,
  counterparty_tax_id TEXT,
  merchant_id         INTEGER REFERENCES merchants(id),
  mcc                 INTEGER,
  category            TEXT REFERENCES categories(name),
  category_source     TEXT CHECK (category_source IN ('rule','mcc','client','agent','import')),
  comment             TEXT,
  doc_ref             TEXT,
  is_internal         INTEGER NOT NULL DEFAULT 0,
  transfer_group      TEXT,
  hold                INTEGER NOT NULL DEFAULT 0,
  import_batch        TEXT REFERENCES import_batches(id),
  created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  updated_at          TEXT,
  UNIQUE (dedup_base, dedup_seq)
);

CREATE TABLE IF NOT EXISTS fx_rates (
  day        TEXT NOT NULL,
  base       TEXT NOT NULL,
  quote      TEXT NOT NULL,
  rate_e8    INTEGER NOT NULL CHECK (typeof(rate_e8)='integer' AND rate_e8 > 0),
  source     TEXT NOT NULL,
  fetched_at TEXT NOT NULL,
  PRIMARY KEY (day, base, quote)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS client_profile (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_cursor (
  source          TEXT NOT NULL,
  account_id      TEXT NOT NULL,
  synced_to       TEXT,
  backfilled_to   TEXT,
  target_from     TEXT,
  fail_count      INTEGER NOT NULL DEFAULT 0,
  next_attempt_at TEXT,
  PRIMARY KEY (source, account_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS sync_log (
  id          INTEGER PRIMARY KEY,
  source      TEXT NOT NULL,
  account_id  TEXT,
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  status      TEXT NOT NULL
              CHECK (status IN ('ok','partial','rate_limited','auth_failed','error','skipped')),
  calls_made  INTEGER NOT NULL DEFAULT 0,
  inserted    INTEGER NOT NULL DEFAULT 0,
  updated     INTEGER NOT NULL DEFAULT 0,
  window_from TEXT,
  window_to   TEXT,
  detail      TEXT
);

CREATE INDEX IF NOT EXISTS idx_tx_acct_date ON tx(account_id, booked_on);
CREATE INDEX IF NOT EXISTS idx_tx_date      ON tx(booked_on);
CREATE INDEX IF NOT EXISTS idx_tx_cat_date  ON tx(category, booked_on);
CREATE INDEX IF NOT EXISTS idx_tx_merchant  ON tx(merchant_id, booked_on);
CREATE INDEX IF NOT EXISTS idx_tx_batch     ON tx(import_batch);
CREATE INDEX IF NOT EXISTS idx_tx_external  ON tx(source_family, external_id)
                                            WHERE external_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_tx_pending   ON tx(booked_on) WHERE category IS NULL;
CREATE INDEX IF NOT EXISTS idx_tx_transfer  ON tx(transfer_group) WHERE transfer_group IS NOT NULL;

INSERT OR IGNORE INTO currencies (code, num, scale, kind, symbol) VALUES
  ('UAH', 980, 2, 'fiat', '₴'),
  ('USD', 840, 2, 'fiat', '$'),
  ('EUR', 978, 2, 'fiat', '€'),
  ('GBP', 826, 2, 'fiat', '£'),
  ('PLN', 985, 2, 'fiat', 'zł'),
  ('CHF', 756, 2, 'fiat', 'CHF'),
  ('CZK', 203, 2, 'fiat', 'Kč'),
  ('JPY', 392, 0, 'fiat', '¥'),
  ('BTC', NULL, 8, 'crypto', '₿'),
  ('ETH', NULL, 8, 'crypto', 'Ξ'),
  ('USDT', NULL, 8, 'crypto', 'USDT'),
  ('USDC', NULL, 8, 'crypto', 'USDC'),
  ('BNB', NULL, 8, 'crypto', 'BNB');

INSERT OR IGNORE INTO categories (name, parent, kind, scope, sort) VALUES
  ('Дохід ФОП',            NULL,        'income',   'fop',      10),
  ('Зарплата',             NULL,        'income',   'personal', 11),
  ('Фріланс',              NULL,        'income',   'any',      12),
  ('Дивіденди',            NULL,        'income',   'any',      13),
  ('Відсотки',             NULL,        'income',   'any',      14),
  ('Повернення',           NULL,        'income',   'any',      15),
  ('Інший дохід',          NULL,        'income',   'any',      19),
  ('Продукти',             NULL,        'expense',  'any',      20),
  ('Кафе і ресторани',     NULL,        'expense',  'any',      21),
  ('Транспорт',            NULL,        'expense',  'any',      22),
  ('Пальне',               'Транспорт', 'expense',  'any',      23),
  ('Житло',                NULL,        'expense',  'any',      24),
  ('Комуналка',            'Житло',     'expense',  'any',      25),
  ('Звʼязок та інтернет',  NULL,        'expense',  'any',      26),
  ('Здоровʼя',             NULL,        'expense',  'any',      27),
  ('Аптека',               'Здоровʼя',  'expense',  'any',      28),
  ('Одяг',                 NULL,        'expense',  'any',      29),
  ('Освіта',               NULL,        'expense',  'any',      30),
  ('Розваги',              NULL,        'expense',  'any',      31),
  ('Подорожі',             NULL,        'expense',  'any',      32),
  ('Підписки',             NULL,        'expense',  'any',      33),
  ('Техніка',              NULL,        'expense',  'any',      34),
  ('Дім і ремонт',         NULL,        'expense',  'any',      35),
  ('Діти',                 NULL,        'expense',  'any',      36),
  ('Домашні тварини',      NULL,        'expense',  'any',      37),
  ('Подарунки',            NULL,        'expense',  'any',      38),
  ('Благодійність',        NULL,        'expense',  'any',      39),
  ('Податки і збори',      NULL,        'expense',  'any',      40),
  ('Банківські комісії',   NULL,        'expense',  'any',      41),
  ('Страхування',          NULL,        'expense',  'any',      42),
  ('Бізнес-витрати',       NULL,        'expense',  'fop',      43),
  ('Інші витрати',         NULL,        'expense',  'any',      49),
  ('Переказ між рахунками',NULL,        'transfer', 'any',      50),
  ('Зняття готівки',       NULL,        'transfer', 'any',      51),
  ('Поповнення готівкою',  NULL,        'transfer', 'any',      52);

INSERT OR IGNORE INTO client_profile (key, value, updated_at) VALUES
  ('base_currency', 'UAH', strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  ('history_months', '12', strftime('%Y-%m-%dT%H:%M:%SZ','now'));

COMMIT;
"""

# V2 — own-account transfers that have only ONE leg in the book.
#
# pair_internal() knew two signals: two matching legs, or counterparty_iban equal to an
# own account's IBAN. Both are blind to the commonest real case: the client keeps ONE
# account in the book and moves money to their own cards in banks the book never sees — monobank's card statement carries no counterparty IBAN
# for a P2P push, so such transactions got is_internal=0 and "Перекази фізособам"
# became the single largest expense category.
#
# The fix is a client-owned list. `own_counterparties` is what the client has confirmed
# is themselves: a name, an IBAN, a card tail. Confirmed once, applied forever.
# `internal_source` records WHICH signal fired, so a wrong call can be found and undone
# instead of being an unexplainable silence in the totals.
_V2 = """
BEGIN;

ALTER TABLE tx ADD COLUMN internal_source TEXT;

CREATE TABLE IF NOT EXISTS own_counterparties (
  id         INTEGER PRIMARY KEY,
  kind       TEXT NOT NULL CHECK (kind IN ('name','iban','pan','keyword')),
  value      TEXT NOT NULL,
  norm       TEXT NOT NULL,
  note       TEXT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  UNIQUE (kind, norm)
);

UPDATE tx SET internal_source = 'legacy' WHERE is_internal = 1 AND internal_source IS NULL;

COMMIT;
"""

# V3 — two answers the client gives that the book had nowhere to keep.
#
# 1. «Рахуй долар по 45,20». The rule "the client's rate beats the NBU" lived only in the
#    prompt, so the agent either multiplied in its head (rule 2 forbids exactly that) or the
#    next report quietly went back to the NBU as if the client had never spoken.
#    `fx_overrides` keeps the rate; tx.fx_source gains 'client' so a converted row says
#    whose rate it carries. SQLite cannot ALTER a CHECK, hence the rebuild below — the
#    documented recipe (sqlite.org/lang_altertable.html §7): ids, rows and indexes are
#    carried over unchanged, and migrate() runs it with foreign_keys OFF as that recipe asks.
#
# 2. «Це переказ між моїми рахунками». The seed has had a kind='transfer' category with
#    exactly that name since V1, and an agent could file the client's own movements under
#    it — yet every total ignored `kind`, so they stayed in expenses and income anyway. The triggers make the category MEAN
#    is_internal on every write path, raw SQL included; internal_source='category' marks
#    what they did, so moving the row to another category undoes only their own work.
#    Only this category: «Зняття готівки» leaves the book for cash nobody tracks — spent,
#    from the book's point of view — and «Поповнення готівкою» on a FOP account can be
#    cash revenue that the tax-group limit has to see.
_V3 = """
BEGIN;

DROP TABLE IF EXISTS tx_v3;

CREATE TABLE tx_v3 (
  id                  INTEGER PRIMARY KEY,
  dedup_base          TEXT NOT NULL,
  dedup_seq           INTEGER NOT NULL DEFAULT 0,
  source              TEXT NOT NULL,
  source_family       TEXT NOT NULL,
  external_id         TEXT,
  account_id          TEXT NOT NULL REFERENCES accounts(id),
  booked_at           TEXT NOT NULL,
  booked_on           TEXT NOT NULL,
  amount_minor        INTEGER NOT NULL CHECK (typeof(amount_minor)='integer'),
  currency            TEXT NOT NULL REFERENCES currencies(code),
  amount_base_minor   INTEGER CHECK (amount_base_minor IS NULL OR typeof(amount_base_minor)='integer'),
  base_currency       TEXT REFERENCES currencies(code),
  fx_rate_e8          INTEGER CHECK (fx_rate_e8 IS NULL OR typeof(fx_rate_e8)='integer'),
  fx_rate_day         TEXT,
  fx_source           TEXT NOT NULL DEFAULT 'none'
                      CHECK (fx_source IN ('same','nbu','implied','binance','client','none')),
  direction           TEXT GENERATED ALWAYS AS
                      (CASE WHEN amount_minor < 0 THEN 'out' ELSE 'in' END) VIRTUAL,
  op_amount_minor     INTEGER,
  op_currency         TEXT,
  commission_minor    INTEGER NOT NULL DEFAULT 0,
  cashback_minor      INTEGER NOT NULL DEFAULT 0,
  balance_after_minor INTEGER,
  counterparty_raw    TEXT NOT NULL DEFAULT '',
  counterparty_clean  TEXT,
  counterparty_iban   TEXT,
  counterparty_tax_id TEXT,
  merchant_id         INTEGER REFERENCES merchants(id),
  mcc                 INTEGER,
  category            TEXT REFERENCES categories(name),
  category_source     TEXT CHECK (category_source IN ('rule','mcc','client','agent','import')),
  comment             TEXT,
  doc_ref             TEXT,
  is_internal         INTEGER NOT NULL DEFAULT 0,
  transfer_group      TEXT,
  hold                INTEGER NOT NULL DEFAULT 0,
  import_batch        TEXT REFERENCES import_batches(id),
  created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  updated_at          TEXT,
  internal_source     TEXT,
  UNIQUE (dedup_base, dedup_seq)
);

INSERT INTO tx_v3 (
  id, dedup_base, dedup_seq, source, source_family, external_id, account_id, booked_at,
  booked_on, amount_minor, currency, amount_base_minor, base_currency, fx_rate_e8,
  fx_rate_day, fx_source, op_amount_minor, op_currency, commission_minor, cashback_minor,
  balance_after_minor, counterparty_raw, counterparty_clean, counterparty_iban,
  counterparty_tax_id, merchant_id, mcc, category, category_source, comment, doc_ref,
  is_internal, transfer_group, hold, import_batch, created_at, updated_at, internal_source)
SELECT
  id, dedup_base, dedup_seq, source, source_family, external_id, account_id, booked_at,
  booked_on, amount_minor, currency, amount_base_minor, base_currency, fx_rate_e8,
  fx_rate_day, fx_source, op_amount_minor, op_currency, commission_minor, cashback_minor,
  balance_after_minor, counterparty_raw, counterparty_clean, counterparty_iban,
  counterparty_tax_id, merchant_id, mcc, category, category_source, comment, doc_ref,
  is_internal, transfer_group, hold, import_batch, created_at, updated_at, internal_source
FROM tx;

DROP TABLE tx;
ALTER TABLE tx_v3 RENAME TO tx;

CREATE INDEX IF NOT EXISTS idx_tx_acct_date ON tx(account_id, booked_on);
CREATE INDEX IF NOT EXISTS idx_tx_date      ON tx(booked_on);
CREATE INDEX IF NOT EXISTS idx_tx_cat_date  ON tx(category, booked_on);
CREATE INDEX IF NOT EXISTS idx_tx_merchant  ON tx(merchant_id, booked_on);
CREATE INDEX IF NOT EXISTS idx_tx_batch     ON tx(import_batch);
CREATE INDEX IF NOT EXISTS idx_tx_external  ON tx(source_family, external_id)
                                            WHERE external_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_tx_pending   ON tx(booked_on) WHERE category IS NULL;
CREATE INDEX IF NOT EXISTS idx_tx_transfer  ON tx(transfer_group) WHERE transfer_group IS NOT NULL;

-- rate_e8 = units of the BASE currency per 1 unit of `currency`, times 1e8 — the same
-- convention as fx_rates, because it is spent by the same to_base_minor().
-- tx_id set → this one operation; NULL → a standing rate for [valid_from, valid_to].
-- prev_* remember what a single-operation override replaced, so clearing it can give
-- back a bank's own exchange rate instead of flattening it to the NBU.
CREATE TABLE IF NOT EXISTS fx_overrides (
  id            INTEGER PRIMARY KEY,
  currency      TEXT NOT NULL REFERENCES currencies(code),
  rate_e8       INTEGER NOT NULL CHECK (typeof(rate_e8)='integer' AND rate_e8 > 0),
  valid_from    TEXT,
  valid_to      TEXT,
  tx_id         INTEGER,
  prev_rate_e8  INTEGER,
  prev_rate_day TEXT,
  prev_source   TEXT,
  note          TEXT,
  created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_fx_overrides_ccy ON fx_overrides(currency, valid_from);
CREATE INDEX IF NOT EXISTS idx_fx_overrides_tx  ON fx_overrides(tx_id) WHERE tx_id IS NOT NULL;

CREATE TRIGGER IF NOT EXISTS tx_transfer_category_ins AFTER INSERT ON tx
WHEN NEW.category = 'Переказ між рахунками' AND NEW.is_internal = 0
BEGIN
  UPDATE tx SET is_internal = 1, internal_source = 'category' WHERE id = NEW.id;
END;

CREATE TRIGGER IF NOT EXISTS tx_transfer_category_set AFTER UPDATE OF category ON tx
WHEN NEW.category = 'Переказ між рахунками' AND NEW.is_internal = 0
BEGIN
  UPDATE tx SET is_internal = 1, internal_source = 'category' WHERE id = NEW.id;
END;

CREATE TRIGGER IF NOT EXISTS tx_transfer_category_unset AFTER UPDATE OF category ON tx
WHEN OLD.category = 'Переказ між рахунками'
 AND COALESCE(NEW.category, '') <> 'Переказ між рахунками'
 AND NEW.internal_source = 'category'
BEGIN
  UPDATE tx SET is_internal = 0, internal_source = NULL WHERE id = NEW.id;
END;

UPDATE tx SET is_internal = 1, internal_source = 'category'
 WHERE category = 'Переказ між рахунками' AND is_internal = 0;

COMMIT;
"""

MIGRATIONS: list[tuple[int, str]] = [(1, _V1), (2, _V2), (3, _V3)]
