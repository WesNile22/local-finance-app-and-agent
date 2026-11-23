"""Build data/synthetic.db: the fake household plus six months of fake spending.

Deterministic (fixed random seed), so evals always see the same data.

    python seed_synthetic.py            # writes data/synthetic.db
    python seed_synthetic.py --db :memory:
"""
from __future__ import annotations

import argparse
import json
import random
from datetime import date
from pathlib import Path

from calc import add_entry
from db import build

HOUSEHOLD = Path(__file__).with_name("synthetic_household.json")
MONTHS = [(2026, m) for m in range(4, 10)]  # Apr-Sep 2026

# How each column gets logged: (number of entries per month, variation, precision)
PATTERNS = {
    "Groceries": (5, 0.15, "rough"), "Fuel": (3, 0.20, "rough"), "Misc": (4, 0.35, "rough"),
    "Electric": (1, 0.25, "exact"), "Heating": (1, 0.40, "exact"), "Water & sewer": (1, 0.10, "exact"),
}
NOTES = {"Groceries": ["Costco", "Whole Foods", "Kroger", "Aldi", "Trader Joe's"],
         "Fuel": ["Shell", "Chevron", "Costco gas"], "Misc": ["Target", "Amazon", "Hardware store", "Takeout"]}


def add_fake_entries(conn, seed: int = 2026) -> None:
    rng = random.Random(seed)
    data = json.loads(HOUSEHOLD.read_text())
    for idx, (y, m) in enumerate(MONTHS):
        for c in data["categories"]:
            name = c["name"]
            freq = c.get("frequency", "monthly")
            if freq != "monthly":
                # yearly and semiannual bills show up once, in the first month of the window
                if idx == 0:
                    add_entry(conn, date(y, m, 5).isoformat(), name, c["amount"], "exact", f"{freq} bill")
                continue
            monthly = c["monthly"]
            if not monthly:
                continue
            n, var, prec = PATTERNS.get(name, (1, 0.0, "exact"))
            month_total = monthly * (1 + rng.uniform(-var, var))
            days = sorted(rng.sample(range(1, 29), n))
            for d in days:
                jitter = rng.uniform(0.8, 1.2) if n > 1 else 1.0
                amt = round(month_total / n * jitter, 0 if prec == "rough" else 2)
                note = rng.choice(NOTES[name]) if name in NOTES else None
                add_entry(conn, date(y, m, d).isoformat(), name, amt, prec, note)


def make(db_path: str = "data/synthetic.db"):
    conn = build(db_path, json.loads(HOUSEHOLD.read_text()))
    add_fake_entries(conn)
    return conn


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/synthetic.db")
    a = ap.parse_args()
    make(a.db)
    print(f"Created {a.db}")
