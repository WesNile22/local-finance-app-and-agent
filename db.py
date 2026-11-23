"""Database setup and loading a household baseline from JSON.

Your real numbers live in a JSON file outside this folder (see
synthetic_household.json for the format). Defaults to the data folder in paths.py:

    python db.py            # reads <data folder>/my_household.json, writes finance.db there
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql")


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA.read_text())


def load_household(conn: sqlite3.Connection, data: dict) -> None:
    """Insert categories, baseline amounts, earners, accounts and scenarios."""
    for i, c in enumerate(data["categories"]):
        cur = conn.execute(
            "INSERT INTO categories(name, kind, is_min_debt, is_housing, sort_order) VALUES (?,?,?,?,?)",
            (c["name"], c["kind"], int(c.get("min_debt", False)), int(c.get("housing", False)), i),
        )
        from calc import to_monthly
        freq = c.get("frequency", "monthly")
        amount = float(c["amount"] if "amount" in c else c.get("monthly", 0))
        conn.execute(
            "INSERT INTO baseline_expenses(category_id, monthly_amount, payoff_month, frequency, period_amount) VALUES (?,?,?,?,?)",
            (cur.lastrowid, to_monthly(amount, freq), c.get("payoff_month"), freq, amount),
        )
    for e in data["earners"]:
        cur = conn.execute("INSERT INTO earners(label) VALUES (?)", (e["label"],))
        conn.execute(
            "INSERT INTO baseline_income(earner_id, gross_monthly, net_monthly, retirement_contrib_monthly)"
            " VALUES (?,?,?,?)",
            (cur.lastrowid, float(e["gross_monthly"]), e.get("net_monthly"),
             float(e.get("retirement_contrib_monthly", 0))),
        )
    for a in data.get("accounts", []):
        conn.execute(
            "INSERT INTO investment_accounts(name, account_type, balance, as_of) VALUES (?,?,?,?)",
            (a["name"], a["type"], float(a["balance"]), a["as_of"]),
        )
    conn.commit()
    # Scenarios go through calc so names are validated the same way the agent's are.
    from calc import create_scenario
    for s in data.get("scenarios", []):
        create_scenario(conn, s["name"], s.get("description", ""), s["overrides"])


def build(path: str | Path, household: dict) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            raise SystemExit(f"{path} already exists; move it aside first.")
    conn = connect(path)
    init(conn)
    load_household(conn, household)
    return conn


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    import paths
    ap.add_argument("--household", default=str(paths.HOUSEHOLD_JSON), help="JSON baseline file")
    ap.add_argument("--db", default=str(paths.REAL_DB))
    args = ap.parse_args()
    paths.ensure_home()
    build(args.db, json.loads(Path(args.household).read_text()))
    print(f"Created {args.db}")
