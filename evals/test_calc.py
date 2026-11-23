"""Unit tests for the deterministic math, checked against hand-calculated values.

    python evals/test_calc.py      (or: python -m pytest evals)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import calc  # noqa: E402
from seed_synthetic import make  # noqa: E402
from tools import dispatch  # noqa: E402


def db():
    return make(":memory:")


def test_baseline_matches_spreadsheet_math():
    s = calc.get_scenario_summary(db())
    assert s["sum"] == 7755
    assert s["sum_minus_childcare"] == 6355
    assert s["minimum_monthly_debt"] == 3485          # Mortgage + second home + loans + car payment
    assert s["gross_monthly_income"] == 14600
    assert s["debts_plus_daycare"] == 4885
    assert s["dti"] == 0.3346                         # 4885 / 14600
    assert s["dti_excl_childcare"] == 0.2387          # 3485 / 14600
    assert s["house_dti"] == 0.1356                   # 1980 / 14600
    assert s["net_monthly_income"] == 10750
    assert s["monthly_surplus_after_expenses"] == 2995   # 10750 - 7755
    assert s["retirement_contrib_monthly"] == 1500


def test_loans_paid_off():
    s = calc.get_scenario_summary(db(), "Loans paid off")
    assert s["sum"] == 7465 and s["minimum_monthly_debt"] == 3195 and s["dti"] == 0.3147


def test_spouse_new_job_comparison():
    c = calc.compare_scenarios(db(), ["Spouse new job"])["scenarios"][0]
    assert c["metrics"]["gross_monthly_income"] == 15500
    assert c["metrics"]["dti"] == 0.3152
    assert c["change_vs_baseline"]["monthly_surplus_after_expenses"] == 600   # 3595 - 2995
    assert c["change_vs_baseline"]["retirement_contrib_monthly"] == 150


def test_what_if_does_not_save():
    conn = db()
    r = calc.what_if(conn, [{"target": "expense", "target_name": "CHILDCARE", "op": "set", "value": 900}])
    assert r["metrics"]["sum"] == 7255
    assert conn.execute("SELECT COUNT(*) FROM scenarios").fetchone()[0] == 3


def test_what_if_on_top_of_scenario():
    r = calc.what_if(db(), [{"target": "expense", "target_name": "loans", "op": "remove"}], "Spouse new job")
    assert r["metrics"]["dti"] == round(4595 / 15500, 4)


def test_bad_names_return_errors_not_crashes():
    conn = db()
    assert "Unknown category" in dispatch(conn, "add_entry", {"entry_date": "2026-10-01", "category": "food",
                                                               "amount": 5, "precision": "rough"})["error"]
    assert "Unknown scenario" in dispatch(conn, "get_scenario_summary", {"scenario": "Lottery"})["error"]
    assert "Bad arguments" in dispatch(conn, "spending_by_category", {"start": "2026-01-01"})["error"]


def test_entries_and_budget():
    conn = db()
    sep = calc.spending_by_category(conn, "2026-09-01", "2026-09-30")
    bva = calc.budget_vs_actual(conn, "2026-09")
    assert sep["total"] == bva["total_actual"]
    assert bva["by_category"]["Mortgage"]["actual"] == 1980
    calc.add_entry(conn, "2026-09-15", "groceries", 100, "rough", "test")
    assert calc.spending_by_category(conn, "2026-09-01", "2026-09-30")["total"] == round(sep["total"] + 100, 2)


def test_create_scenario_round_trip():
    conn = db()
    calc.create_scenario(conn, "Childcare ends", "kids in school",
                         [{"target": "expense", "target_name": "Childcare", "op": "remove"}])
    assert calc.get_scenario_summary(conn, "childcare ends")["sum"] == 6355


def test_monte_carlo_is_reproducible_and_sane():
    conn = db()
    a = calc.monte_carlo(conn, 20, 30, 90000)
    b = calc.monte_carlo(conn, 20, 30, 90000)
    assert a == b
    assert a["inputs"]["starting_balance"] == 259200  # excludes cash
    assert a["inputs"]["monthly_contribution"] == 1500
    more = calc.monte_carlo(conn, 20, 30, 90000, scenario="Both switch")
    assert more["success_probability"] >= a["success_probability"]
    assert 0 <= a["success_probability"] <= 1


def test_monte_carlo_yearly_bands():
    r = calc.monte_carlo(db(), 20, 30, 90000)
    assert len(r["yearly"]) == 51 and r["yearly"][0]["year"] == 0
    assert all(y["p10"] <= y["p50"] <= y["p90"] for y in r["yearly"])


def test_entry_edit_and_delete():
    c = db()
    e = calc.list_entries(c, "2026-09-01", "2026-09-30", "groceries")
    assert e["entries"] and e["total"] == calc.spending_by_category(c, "2026-09-01", "2026-09-30", "groceries")["total"]
    eid = e["entries"][0]["id"]
    calc.update_entry(c, eid, "2026-09-02", "misc", 12.5, "exact", "test")
    row = [x for x in calc.list_entries(c, "2026-09-02", "2026-09-02")["entries"] if x["id"] == eid][0]
    assert row["category"] == "Misc" and row["amount"] == 12.5
    calc.delete_entry(c, eid)
    try:
        calc.delete_entry(c, eid)
        assert False
    except calc.FinanceError:
        pass


def test_scenario_delete_and_setup_edit():
    c = db()
    calc.delete_scenario(c, "Loans paid off")
    assert "Loans paid off" not in [s["name"] for s in calc.list_scenarios(c)["scenarios"]]
    setup = calc.get_setup(c)
    cats = [dict(x, amount=x["amount"] + (100 if x["name"] == "Groceries" else 0)) for x in setup["categories"]]
    calc.save_setup(c, cats, setup["earners"])
    assert calc.get_scenario_summary(c)["sum"] == 7855
    calc.save_account(c, "Test", "cash", 100, "2026-10-01")
    acc = [a for a in calc.get_setup(c)["accounts"] if a["name"] == "Test"][0]
    calc.delete_account(c, acc["id"])


def test_frequencies_convert_to_monthly_equivalents():
    c = db()
    setup = {x["name"]: x for x in calc.get_setup(c)["categories"]}
    assert (setup["Home insurance"]["amount"], setup["Home insurance"]["frequency"], setup["Home insurance"]["monthly"]) == (1800, "yearly", 150)
    assert (setup["Car insurance"]["amount"], setup["Car insurance"]["monthly"]) == (900, 150)
    # a yearly bill raised to 3,000 a year adds 100 a month to every monthly total
    cats = [dict(x, amount=3000) if x["name"] == "Home insurance" else x for x in calc.get_setup(c)["categories"]]
    calc.save_setup(c, cats, calc.get_setup(c)["earners"])
    assert calc.get_scenario_summary(c)["sum"] == 7855
    assert calc.budget_vs_actual(c, "2026-09")["by_category"]["Home insurance"]["frequency"] == "yearly"
    try:
        calc.to_monthly(100, "weekly")
        assert False
    except calc.FinanceError:
        pass


def test_old_databases_are_upgraded():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.executescript("""CREATE TABLE baseline_expenses (category_id INTEGER PRIMARY KEY, monthly_amount REAL NOT NULL, payoff_month TEXT);
                          INSERT INTO baseline_expenses VALUES (1, 100, NULL);""")
    calc.ensure_schema(conn)
    assert conn.execute("SELECT frequency, period_amount FROM baseline_expenses").fetchone() == ("monthly", None)
    calc.ensure_schema(conn)  # idempotent


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)} passed")
