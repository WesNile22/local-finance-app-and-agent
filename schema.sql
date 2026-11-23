-- Household finance schema. Mirrors the spreadsheet: expense columns,
-- per-person income, key ratios (computed in calc.py, never stored),
-- and scenarios layered on top of one baseline.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS earners (
  id    INTEGER PRIMARY KEY,
  label TEXT NOT NULL UNIQUE                -- e.g. 'me', 'spouse'
);

CREATE TABLE IF NOT EXISTS categories (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE,         -- same names as the spreadsheet columns
  kind        TEXT NOT NULL CHECK (kind IN
                ('housing_debt','debt','utility','living','childcare','insurance','pet','other')),
  is_min_debt INTEGER NOT NULL DEFAULT 0,   -- counts toward "minimum monthly debt"
  is_housing  INTEGER NOT NULL DEFAULT 0,   -- counts toward House DTI
  sort_order  INTEGER NOT NULL DEFAULT 0
);

-- The "current" monthly amount for each column. Doubles as the monthly budget.
CREATE TABLE IF NOT EXISTS baseline_expenses (
  category_id    INTEGER PRIMARY KEY REFERENCES categories(id),
  monthly_amount REAL NOT NULL,             -- always the monthly equivalent; every ratio uses this
  payoff_month   TEXT,                      -- optional YYYY-MM for debts nearing done
  frequency      TEXT NOT NULL DEFAULT 'monthly',  -- monthly, quarterly, semiannual or yearly
  period_amount  REAL                       -- what you actually pay each period (NULL = monthly_amount)
);

CREATE TABLE IF NOT EXISTS baseline_income (
  earner_id                  INTEGER PRIMARY KEY REFERENCES earners(id),
  gross_monthly              REAL NOT NULL,
  net_monthly                REAL,          -- optional take-home
  retirement_contrib_monthly REAL NOT NULL DEFAULT 0  -- employee + employer match
);

-- A scenario is a named set of changes on top of the baseline.
CREATE TABLE IF NOT EXISTS scenarios (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE,
  description TEXT,
  created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS scenario_overrides (
  id          INTEGER PRIMARY KEY,
  scenario_id INTEGER NOT NULL REFERENCES scenarios(id) ON DELETE CASCADE,
  target      TEXT NOT NULL CHECK (target IN
                ('expense','gross_income','net_income','retirement_contrib')),
  target_name TEXT NOT NULL,                -- category name or earner label
  op          TEXT NOT NULL CHECK (op IN ('set','delta','remove')),
  value       REAL
);

-- Actual spending, exact or rough.
CREATE TABLE IF NOT EXISTS entries (
  id          INTEGER PRIMARY KEY,
  entry_date  TEXT NOT NULL,                -- YYYY-MM-DD
  category_id INTEGER NOT NULL REFERENCES categories(id),
  amount      REAL NOT NULL CHECK (amount > 0),
  precision   TEXT NOT NULL DEFAULT 'rough' CHECK (precision IN ('exact','rough')),
  note        TEXT,
  created_at  TEXT NOT NULL DEFAULT (datetime('now')),
  batch_id    INTEGER                       -- set when added by a document import, so it can be undone
);
CREATE INDEX IF NOT EXISTS idx_entries_date ON entries(entry_date);

-- One row per document import, for undo.
CREATE TABLE IF NOT EXISTS import_batches (
  id          INTEGER PRIMARY KEY,
  source      TEXT,
  created_at  TEXT NOT NULL DEFAULT (datetime('now')),
  entry_count INTEGER NOT NULL,
  total       REAL NOT NULL,
  undone_at   TEXT
);

-- Investment balances for Monte Carlo (and later, net worth).
CREATE TABLE IF NOT EXISTS investment_accounts (
  id           INTEGER PRIMARY KEY,
  name         TEXT NOT NULL UNIQUE,
  account_type TEXT NOT NULL CHECK (account_type IN ('retirement','taxable','hsa','cash','other')),
  balance      REAL NOT NULL,
  as_of        TEXT NOT NULL
);

-- Remembered merchant -> category choices from document import.
CREATE TABLE IF NOT EXISTS merchant_rules (
  merchant_key TEXT PRIMARY KEY,
  category_id  INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE
);
