"""Deterministic household math. The model never does arithmetic; it calls these.

Ratio definitions (match the spreadsheet):
  sum                  = all expense columns
  sum_minus_childcare  = sum - Childcare
  minimum_monthly_debt = columns flagged min_debt (Mortgage, second home, loans, car)
  debts_plus_daycare   = minimum_monthly_debt + Childcare
  dti                  = debts_plus_daycare / gross monthly income
  dti_excl_childcare   = minimum_monthly_debt / gross   (the usual lender back-end DTI)
  house_dti            = housing-flagged columns / gross (lender front-end DTI)
Ratios are fractions: 0.25 means 25%.
"""
from __future__ import annotations

import sqlite3
from copy import deepcopy
from datetime import date

BASELINE = "Baseline"
PERIODS = {"monthly": 1, "quarterly": 3, "semiannual": 6, "yearly": 12}
KEY_METRICS = [
    "sum", "sum_minus_childcare", "minimum_monthly_debt", "gross_monthly_income",
    "debts_plus_daycare", "dti", "dti_excl_childcare", "house_dti",
    "net_monthly_income", "monthly_surplus_after_expenses", "retirement_contrib_monthly",
]
INCOME_FIELD = {"gross_income": "gross", "net_income": "net", "retirement_contrib": "retirement_contrib"}


class FinanceError(ValueError):
    """Bad input; the message is shown to the model so it can correct itself."""


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Upgrade databases created by older versions of the app. Safe to call on every connection."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(baseline_expenses)")}
    if cols and "frequency" not in cols:
        conn.execute("ALTER TABLE baseline_expenses ADD COLUMN frequency TEXT NOT NULL DEFAULT 'monthly'")
        conn.execute("ALTER TABLE baseline_expenses ADD COLUMN period_amount REAL")
        conn.commit()
    entry_cols = {r[1] for r in conn.execute("PRAGMA table_info(entries)")}
    if entry_cols and "batch_id" not in entry_cols:
        conn.execute("ALTER TABLE entries ADD COLUMN batch_id INTEGER")
        conn.commit()
    if entry_cols:
        conn.execute("CREATE TABLE IF NOT EXISTS import_batches (id INTEGER PRIMARY KEY, source TEXT, "
                     "created_at TEXT NOT NULL DEFAULT (datetime('now')), entry_count INTEGER NOT NULL, "
                     "total REAL NOT NULL, undone_at TEXT)")


def to_monthly(amount, frequency: str = "monthly") -> float:
    if frequency not in PERIODS:
        raise FinanceError(f"frequency must be one of: {', '.join(PERIODS)}")
    return round(float(amount) / PERIODS[frequency], 2)


def _r(x):
    return None if x is None else round(float(x), 2)


def _ratio(n, d):
    return round(n / d, 4) if d else None


# ---------- loading state ----------

def load_baseline(conn: sqlite3.Connection) -> dict:
    cats, expenses, income = {}, {}, {}
    ensure_schema(conn)
    for name, kind, md, hs, amt, freq in conn.execute(
        "SELECT c.name, c.kind, c.is_min_debt, c.is_housing, COALESCE(b.monthly_amount, 0), COALESCE(b.frequency, 'monthly') "
        "FROM categories c LEFT JOIN baseline_expenses b ON b.category_id = c.id ORDER BY c.sort_order"
    ):
        cats[name] = {"kind": kind, "is_min_debt": bool(md), "is_housing": bool(hs), "frequency": freq}
        expenses[name] = float(amt)
    for label, g, n, rc in conn.execute(
        "SELECT e.label, i.gross_monthly, i.net_monthly, i.retirement_contrib_monthly "
        "FROM earners e JOIN baseline_income i ON i.earner_id = e.id ORDER BY e.id"
    ):
        income[label] = {"gross": g, "net": n, "retirement_contrib": rc}
    return {"categories": cats, "expenses": expenses, "income": income}


def resolve_category(state: dict, name: str) -> str:
    want = str(name).strip().lower()
    for c in state["categories"]:
        if c.lower() == want:
            return c
    raise FinanceError(f"Unknown category '{name}'. Valid: {', '.join(state['categories'])}")


def resolve_earner(state: dict, label: str) -> str:
    want = str(label).strip().lower()
    for e in state["income"]:
        if e.lower() == want:
            return e
    raise FinanceError(f"Unknown earner '{label}'. Valid: {', '.join(state['income'])}")


def _apply(cur, op, val):
    if op == "remove":
        return 0.0
    if val is None:
        raise FinanceError(f"op '{op}' needs a value")
    if op == "set":
        return float(val)
    if op == "delta":
        return float(cur or 0) + float(val)
    raise FinanceError(f"Unknown op '{op}' (use set, delta or remove)")


def apply_overrides(state: dict, overrides: list[dict]) -> dict:
    s = deepcopy(state)
    for o in overrides or []:
        target, name, op = o.get("target"), o.get("target_name"), o.get("op")
        if target == "expense":
            c = resolve_category(s, name)
            s["expenses"][c] = _apply(s["expenses"][c], op, o.get("value"))
        elif target in INCOME_FIELD:
            e = resolve_earner(s, name)
            f = INCOME_FIELD[target]
            s["income"][e][f] = _apply(s["income"][e][f], op, o.get("value"))
        else:
            raise FinanceError(f"Unknown target '{target}' (use expense, gross_income, net_income, retirement_contrib)")
    return s


def scenario_overrides(conn, name: str) -> list[dict]:
    row = conn.execute("SELECT id FROM scenarios WHERE lower(name) = lower(?)", (name.strip(),)).fetchone()
    if not row:
        names = [r[0] for r in conn.execute("SELECT name FROM scenarios ORDER BY id")]
        raise FinanceError(f"Unknown scenario '{name}'. Saved: {', '.join([BASELINE] + names)}")
    return [
        {"target": t, "target_name": n, "op": op, "value": v}
        for t, n, op, v in conn.execute(
            "SELECT target, target_name, op, value FROM scenario_overrides WHERE scenario_id = ? ORDER BY id",
            (row[0],))
    ]


def scenario_state(conn, name: str | None = None) -> dict:
    base = load_baseline(conn)
    if not name or name.strip().lower() == BASELINE.lower():
        return base
    return apply_overrides(base, scenario_overrides(conn, name))


# ---------- the spreadsheet math ----------

def summarize(state: dict) -> dict:
    cats, ex, inc = state["categories"], state["expenses"], state["income"]
    total = sum(ex.values())
    childcare = sum(v for k, v in ex.items() if cats[k]["kind"] == "childcare")
    min_debt = sum(v for k, v in ex.items() if cats[k]["is_min_debt"])
    housing = sum(v for k, v in ex.items() if cats[k]["is_housing"])
    gross = sum(i["gross"] for i in inc.values())
    nets = [i["net"] for i in inc.values()]
    net = sum(nets) if nets and all(n is not None for n in nets) else None
    surplus = net - total if net is not None else None
    return {
        "expenses_by_category": {k: _r(v) for k, v in ex.items()},
        "sum": _r(total),
        "sum_minus_childcare": _r(total - childcare),
        "minimum_monthly_debt": _r(min_debt),
        "gross_monthly_income": _r(gross),
        "gross_income_by_earner": {k: _r(v["gross"]) for k, v in inc.items()},
        "debts_plus_daycare": _r(min_debt + childcare),
        "dti": _ratio(min_debt + childcare, gross),
        "dti_excl_childcare": _ratio(min_debt, gross),
        "house_dti": _ratio(housing, gross),
        "net_monthly_income": _r(net),
        "monthly_surplus_after_expenses": _r(surplus),
        "surplus_pct_of_net": _ratio(surplus, net) if surplus is not None else None,
        "retirement_contrib_monthly": _r(sum(i["retirement_contrib"] for i in inc.values())),
    }


def get_scenario_summary(conn, scenario: str | None = None) -> dict:
    return {"scenario": scenario or BASELINE, **summarize(scenario_state(conn, scenario))}


def _compare_one(base_state, state, label):
    b, s = summarize(base_state), summarize(state)
    delta = {}
    for k in KEY_METRICS:
        if b[k] is not None and s[k] is not None:
            delta[k] = round(s[k] - b[k], 4 if k in ("dti", "dti_excl_childcare", "house_dti") else 2)
    changed = {
        c: {"baseline": _r(base_state["expenses"][c]), "scenario": _r(state["expenses"][c])}
        for c in state["expenses"] if abs(state["expenses"][c] - base_state["expenses"][c]) > 1e-9
    }
    return {"scenario": label, "metrics": {k: s[k] for k in KEY_METRICS},
            "change_vs_baseline": delta, "changed_expenses": changed}


def compare_scenarios(conn, scenarios: list[str]) -> dict:
    base = load_baseline(conn)
    out = {"baseline": {k: summarize(base)[k] for k in KEY_METRICS}, "scenarios": []}
    for name in scenarios:
        if name.strip().lower() == BASELINE.lower():
            continue
        out["scenarios"].append(_compare_one(base, scenario_state(conn, name), name))
    return out


def what_if(conn, overrides: list[dict], base_scenario: str | None = None) -> dict:
    """Hypothetical changes, not saved. Changes are applied on top of base_scenario."""
    start = scenario_state(conn, base_scenario)
    result = _compare_one(load_baseline(conn), apply_overrides(start, overrides), "what-if")
    result["applied_on_top_of"] = base_scenario or BASELINE
    return result


def list_scenarios(conn) -> dict:
    out = [{"name": BASELINE, "description": "current numbers", "changes": []}]
    for sid, name, desc in conn.execute("SELECT id, name, description FROM scenarios ORDER BY id"):
        changes = [
            f"{n} {t.replace('_', ' ')}: {op}" + ("" if v is None else f" {v:g}")
            for t, n, op, v in conn.execute(
                "SELECT target, target_name, op, value FROM scenario_overrides WHERE scenario_id=? ORDER BY id", (sid,))
        ]
        out.append({"name": name, "description": desc, "changes": changes})
    return {"scenarios": out}


def create_scenario(conn, name: str, description: str, overrides: list[dict]) -> dict:
    name = (name or "").strip()
    if not name or name.lower() == BASELINE.lower():
        raise FinanceError("Scenario needs a name other than Baseline")
    if conn.execute("SELECT 1 FROM scenarios WHERE lower(name)=lower(?)", (name,)).fetchone():
        raise FinanceError(f"A scenario named '{name}' already exists")
    if not overrides:
        raise FinanceError("Scenario needs at least one change")
    base = load_baseline(conn)
    apply_overrides(base, overrides)  # validates everything before writing
    cur = conn.execute("INSERT INTO scenarios(name, description) VALUES (?,?)", (name, description or ""))
    for o in overrides:
        t = o["target"]
        n = resolve_category(base, o["target_name"]) if t == "expense" else resolve_earner(base, o["target_name"])
        conn.execute(
            "INSERT INTO scenario_overrides(scenario_id, target, target_name, op, value) VALUES (?,?,?,?,?)",
            (cur.lastrowid, t, n, o["op"], o.get("value")))
    conn.commit()
    return {"status": "saved", "scenario": name, **_compare_one(base, scenario_state(conn, name), name)}


# ---------- actual spending ----------

def _parse_date(s, field):
    try:
        return date.fromisoformat(str(s)).isoformat()
    except ValueError:
        raise FinanceError(f"{field} must be YYYY-MM-DD, got '{s}'")


def add_entry(conn, entry_date: str, category: str, amount: float,
              precision: str = "rough", note: str | None = None) -> dict:
    d = _parse_date(entry_date, "entry_date")
    c = resolve_category(load_baseline(conn), category)
    amt = float(amount)
    if amt <= 0:
        raise FinanceError("amount must be positive")
    if precision not in ("exact", "rough"):
        raise FinanceError("precision must be 'exact' or 'rough'")
    cid = conn.execute("SELECT id FROM categories WHERE name=?", (c,)).fetchone()[0]
    cur = conn.execute("INSERT INTO entries(entry_date, category_id, amount, precision, note) VALUES (?,?,?,?,?)",
                       (d, cid, amt, precision, note))
    conn.commit()
    return {"status": "saved", "id": cur.lastrowid, "entry_date": d, "category": c,
            "amount": _r(amt), "precision": precision, "note": note}


def spending_by_category(conn, start_date: str, end_date: str, category: str | None = None) -> dict:
    s, e = _parse_date(start_date, "start_date"), _parse_date(end_date, "end_date")
    if s > e:
        raise FinanceError("start_date is after end_date")
    sql = ("SELECT c.name, SUM(x.amount), COUNT(*), SUM(x.precision='rough') FROM entries x "
           "JOIN categories c ON c.id = x.category_id WHERE x.entry_date BETWEEN ? AND ?")
    params = [s, e]
    if category:
        sql += " AND c.name = ?"
        params.append(resolve_category(load_baseline(conn), category))
    sql += " GROUP BY c.name ORDER BY c.sort_order"
    rows = conn.execute(sql, params).fetchall()
    return {
        "start_date": s, "end_date": e,
        "total": _r(sum(r[1] for r in rows)),
        "by_category": {r[0]: _r(r[1]) for r in rows},
        "entry_count": sum(r[2] for r in rows),
        "rough_entry_count": sum(r[3] for r in rows),
    }


def budget_vs_actual(conn, month: str, scenario: str | None = None) -> dict:
    try:
        y, m = (int(p) for p in month.split("-"))
        start = date(y, m, 1)
    except (ValueError, AttributeError):
        raise FinanceError(f"month must be YYYY-MM, got '{month}'")
    end = date(y + (m == 12), m % 12 + 1, 1)
    sstate = scenario_state(conn, scenario)
    budget, state_cats = sstate["expenses"], sstate["categories"]
    actual = dict(conn.execute(
        "SELECT c.name, SUM(x.amount) FROM entries x JOIN categories c ON c.id=x.category_id "
        "WHERE x.entry_date >= ? AND x.entry_date < ? GROUP BY c.name", (start.isoformat(), end.isoformat())))
    rows = {}
    for c, b in budget.items():
        a = actual.get(c, 0.0)
        if b or a:
            rows[c] = {"budget": _r(b), "actual": _r(a), "remaining": _r(b - a), "pct_used": _ratio(a, b),
                       "frequency": state_cats[c].get("frequency", "monthly")}
    tb, ta = sum(budget.values()), sum(actual.values())
    return {"month": month, "budget_from": scenario or BASELINE, "by_category": rows,
            "total_budget": _r(tb), "total_actual": _r(ta), "total_remaining": _r(tb - ta)}


# ---------- Monte Carlo ----------

def monte_carlo(conn, years_to_retirement: int, retirement_years: int, annual_spending: float,
                scenario: str | None = None, expected_real_return: float = 0.05, volatility: float = 0.15,
                extra_monthly_contribution: float = 0.0, starting_balance: float | None = None,
                n_sims: int = 10000, seed: int = 7) -> dict:
    """Annual-step simulation in real (inflation-adjusted) dollars.

    Contributions come from the scenario's retirement_contrib (both earners) plus any extra.
    Success = money never runs out during retirement_years.
    """
    import numpy as np

    ytr, ry = int(years_to_retirement), int(retirement_years)
    if not (0 <= ytr <= 60 and 1 <= ry <= 60):
        raise FinanceError("years_to_retirement must be 0-60 and retirement_years 1-60")
    if not (-0.05 <= expected_real_return <= 0.15 and 0 <= volatility <= 0.5):
        raise FinanceError("expected_real_return must be -0.05..0.15 and volatility 0..0.5")
    n = max(1000, min(int(n_sims), 100000))
    state = scenario_state(conn, scenario)
    contrib_monthly = sum(i["retirement_contrib"] for i in state["income"].values()) + float(extra_monthly_contribution)
    if starting_balance is None:
        starting_balance = conn.execute(
            "SELECT COALESCE(SUM(balance),0) FROM investment_accounts WHERE account_type != 'cash'").fetchone()[0]

    rng = np.random.default_rng(seed)
    returns = np.clip(rng.normal(expected_real_return, volatility, size=(n, ytr + ry)), -0.95, None)
    bal = np.full(n, float(starting_balance))
    at_retirement = bal.copy()
    depleted = np.zeros(n, dtype=bool)
    yearly = [{"year": 0, **{f"p{q}": _r(np.percentile(bal, q)) for q in (10, 50, 90)}}]
    for y in range(ytr + ry):
        bal = bal * (1 + returns[:, y])
        if y < ytr:
            bal += contrib_monthly * 12
            if y == ytr - 1:
                at_retirement = bal.copy()
        else:
            bal -= annual_spending
            depleted |= bal <= 0
            bal = np.where(depleted, 0.0, bal)
        yearly.append({"year": y + 1, **{f"p{q}": _r(np.percentile(bal, q)) for q in (10, 50, 90)}})

    pct = lambda a: {f"p{q}": _r(np.percentile(a, q)) for q in (10, 50, 90)}
    return {
        "scenario": scenario or BASELINE,
        "inputs": {"starting_balance": _r(starting_balance), "monthly_contribution": _r(contrib_monthly),
                   "years_to_retirement": ytr, "retirement_years": ry, "annual_spending": _r(annual_spending),
                   "expected_real_return": expected_real_return, "volatility": volatility, "n_sims": n},
        "success_probability": round(float(1 - depleted.mean()), 4),
        "balance_at_retirement": pct(at_retirement),
        "ending_balance": pct(bal),
        "yearly": yearly,
        "notes": "Inflation-adjusted dollars, annual steps, normally distributed returns. "
                 "Results depend heavily on the return and volatility assumptions.",
    }


def list_categories(conn) -> dict:
    st = load_baseline(conn)
    payoff = dict(conn.execute(
        "SELECT c.name, b.payoff_month FROM baseline_expenses b JOIN categories c ON c.id=b.category_id "
        "WHERE b.payoff_month IS NOT NULL"))
    return {
        "categories": [{"name": k, **v, **({"payoff_month": payoff[k]} if k in payoff else {})}
                       for k, v in st["categories"].items()],
        "earners": list(st["income"]),
    }


# ---------- editing (used by the web UI) ----------

def list_entries(conn, start_date: str, end_date: str, category: str | None = None) -> dict:
    s, e = _parse_date(start_date, "start_date"), _parse_date(end_date, "end_date")
    sql = ("SELECT x.id, x.entry_date, c.name, x.amount, x.precision, x.note FROM entries x "
           "JOIN categories c ON c.id = x.category_id WHERE x.entry_date BETWEEN ? AND ?")
    params = [s, e]
    if category:
        sql += " AND c.name = ?"
        params.append(resolve_category(load_baseline(conn), category))
    sql += " ORDER BY x.entry_date DESC, x.id DESC"
    rows = [{"id": i, "entry_date": d, "category": c, "amount": _r(a), "precision": p, "note": n}
            for i, d, c, a, p, n in conn.execute(sql, params)]
    return {"entries": rows, "total": _r(sum(r["amount"] for r in rows))}


def update_entry(conn, entry_id: int, entry_date: str, category: str, amount: float,
                 precision: str = "exact", note: str | None = None) -> dict:
    if not conn.execute("SELECT 1 FROM entries WHERE id=?", (entry_id,)).fetchone():
        raise FinanceError(f"No entry with id {entry_id}")
    d = _parse_date(entry_date, "entry_date")
    c = resolve_category(load_baseline(conn), category)
    amt = float(amount)
    if amt <= 0:
        raise FinanceError("amount must be positive")
    if precision not in ("exact", "rough"):
        raise FinanceError("precision must be 'exact' or 'rough'")
    cid = conn.execute("SELECT id FROM categories WHERE name=?", (c,)).fetchone()[0]
    conn.execute("UPDATE entries SET entry_date=?, category_id=?, amount=?, precision=?, note=? WHERE id=?",
                 (d, cid, amt, precision, note or None, entry_id))
    conn.commit()
    return {"status": "saved", "id": entry_id}


def delete_entry(conn, entry_id: int) -> dict:
    cur = conn.execute("DELETE FROM entries WHERE id=?", (entry_id,))
    conn.commit()
    if not cur.rowcount:
        raise FinanceError(f"No entry with id {entry_id}")
    return {"status": "deleted", "id": entry_id}


def delete_scenario(conn, name: str) -> dict:
    cur = conn.execute("DELETE FROM scenarios WHERE lower(name)=lower(?)", (name.strip(),))
    conn.commit()
    if not cur.rowcount:
        raise FinanceError(f"Unknown scenario '{name}'")
    return {"status": "deleted", "scenario": name}


def get_setup(conn) -> dict:
    ensure_schema(conn)
    cats = [{"name": n, "kind": k, "monthly": _r(m), "amount": _r(m if pa is None else pa), "frequency": fq or "monthly",
             "payoff_month": p, "is_min_debt": bool(md), "is_housing": bool(hs)}
            for n, k, m, p, md, hs, fq, pa in conn.execute(
                "SELECT c.name, c.kind, COALESCE(b.monthly_amount,0), b.payoff_month, c.is_min_debt, c.is_housing, "
                "b.frequency, b.period_amount "
                "FROM categories c LEFT JOIN baseline_expenses b ON b.category_id=c.id ORDER BY c.sort_order")]
    earners = [{"label": l, "gross_monthly": _r(g), "net_monthly": _r(n), "retirement_contrib_monthly": _r(r)}
               for l, g, n, r in conn.execute(
                   "SELECT e.label, i.gross_monthly, i.net_monthly, i.retirement_contrib_monthly "
                   "FROM earners e JOIN baseline_income i ON i.earner_id=e.id ORDER BY e.id")]
    accounts = [{"id": i, "name": n, "type": t, "balance": _r(b), "as_of": a}
                for i, n, t, b, a in conn.execute(
                    "SELECT id, name, account_type, balance, as_of FROM investment_accounts ORDER BY id")]
    return {"categories": cats, "earners": earners, "accounts": accounts}


def save_setup(conn, categories: list[dict], earners: list[dict]) -> dict:
    """Update baseline amounts and income. Category/earner names are fixed; only numbers change."""
    state = load_baseline(conn)
    for c in categories:
        name = resolve_category(state, c["name"])
        freq = c.get("frequency") or "monthly"
        amt = float(c["amount"] if c.get("amount") is not None else c["monthly"])
        if amt < 0:
            raise FinanceError(f"{name}: amount can't be negative")
        monthly = to_monthly(amt, freq)
        pm = c.get("payoff_month") or None
        if pm:
            try:
                y, m = (int(p) for p in pm.split("-"))
                date(y, m, 1)
            except (ValueError, AttributeError):
                raise FinanceError(f"{name}: payoff_month must be YYYY-MM")
        cid = conn.execute("SELECT id FROM categories WHERE name=?", (name,)).fetchone()[0]
        conn.execute("UPDATE baseline_expenses SET monthly_amount=?, period_amount=?, frequency=?, payoff_month=? WHERE category_id=?",
                     (monthly, amt, freq, pm, cid))
    for e in earners:
        label = resolve_earner(state, e["label"])
        net = e.get("net_monthly")
        conn.execute(
            "UPDATE baseline_income SET gross_monthly=?, net_monthly=?, retirement_contrib_monthly=? "
            "WHERE earner_id=(SELECT id FROM earners WHERE label=?)",
            (float(e["gross_monthly"]), None if net in (None, "") else float(net),
             float(e.get("retirement_contrib_monthly") or 0), label))
    conn.commit()
    return {"status": "saved"}


def save_account(conn, name: str, account_type: str, balance: float, as_of: str, account_id: int | None = None) -> dict:
    if account_type not in ("retirement", "taxable", "hsa", "cash", "other"):
        raise FinanceError("account_type must be retirement, taxable, hsa, cash or other")
    name = (name or "").strip()
    if not name:
        raise FinanceError("Account needs a name")
    a = _parse_date(as_of, "as_of")
    try:
        if account_id:
            conn.execute("UPDATE investment_accounts SET name=?, account_type=?, balance=?, as_of=? WHERE id=?",
                         (name, account_type, float(balance), a, account_id))
        else:
            conn.execute("INSERT INTO investment_accounts(name, account_type, balance, as_of) VALUES (?,?,?,?)",
                         (name, account_type, float(balance), a))
    except sqlite3.IntegrityError:
        raise FinanceError(f"An account named '{name}' already exists")
    conn.commit()
    return {"status": "saved"}


def delete_account(conn, account_id: int) -> dict:
    cur = conn.execute("DELETE FROM investment_accounts WHERE id=?", (account_id,))
    conn.commit()
    if not cur.rowcount:
        raise FinanceError(f"No account with id {account_id}")
    return {"status": "deleted"}


# ---------- document import helpers ----------

def _ensure_rules_table(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS merchant_rules (merchant_key TEXT PRIMARY KEY, "
                 "category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE)")


def merchant_rules(conn) -> dict[str, str]:
    _ensure_rules_table(conn)
    return dict(conn.execute("SELECT r.merchant_key, c.name FROM merchant_rules r JOIN categories c ON c.id=r.category_id"))


def existing_amounts(conn, start_date: str, end_date: str) -> set[tuple[str, float]]:
    return {(d, round(a, 2)) for d, a in conn.execute(
        "SELECT entry_date, amount FROM entries WHERE entry_date BETWEEN ? AND ?", (start_date, end_date))}


def add_entries(conn, rows: list[dict], source: str | None = None) -> dict:
    """Insert many entries atomically as one import batch that undo_import can remove in one step.
    Each row: date, category, amount, note, optional remember_key."""
    if not rows:
        raise FinanceError("Nothing to import")
    state = load_baseline(conn)
    _ensure_rules_table(conn)
    ids = dict(conn.execute("SELECT name, id FROM categories"))
    clean = []
    for i, r in enumerate(rows, 1):
        d = _parse_date(r.get("date"), f"row {i} date")
        cat = resolve_category(state, r.get("category") or "")
        amt = float(r.get("amount"))
        if amt <= 0:
            raise FinanceError(f"row {i}: amount must be positive")
        clean.append((d, cat, round(amt, 2), (r.get("note") or "")[:200] or None, r.get("remember_key")))
    total = _r(sum(c[2] for c in clean))
    try:
        batch = conn.execute("INSERT INTO import_batches(source, entry_count, total) VALUES (?,?,?)",
                             ((source or "")[:120] or None, len(clean), total)).lastrowid
        for d, cat, amt, note, key in clean:
            conn.execute("INSERT INTO entries(entry_date, category_id, amount, precision, note, batch_id) VALUES (?,?,?,?,?,?)",
                         (d, ids[cat], amt, "exact", note, batch))
            if key:
                conn.execute("INSERT INTO merchant_rules(merchant_key, category_id) VALUES (?,?) "
                             "ON CONFLICT(merchant_key) DO UPDATE SET category_id=excluded.category_id", (key, ids[cat]))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    months = sorted({c[0][:7] for c in clean})
    return {"status": "saved", "batch_id": batch, "count": len(clean), "total": total, "months": months}


def last_import(conn) -> int | None:
    ensure_schema(conn)
    row = conn.execute("SELECT id FROM import_batches WHERE undone_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
    return row[0] if row else None


def undo_import(conn, batch_id: int | None = None) -> dict:
    """Remove every entry an import added. Remembered merchant categories are kept."""
    ensure_schema(conn)
    if batch_id is None:
        batch_id = last_import(conn)
        if batch_id is None:
            raise FinanceError("There's no import to undo")
    row = conn.execute("SELECT source, undone_at FROM import_batches WHERE id=?", (int(batch_id),)).fetchone()
    if not row:
        raise FinanceError(f"No import with id {batch_id}")
    if row[1]:
        raise FinanceError("That import was already undone")
    n, total = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount),0) FROM entries WHERE batch_id=?", (int(batch_id),)).fetchone()
    conn.execute("DELETE FROM entries WHERE batch_id=?", (int(batch_id),))
    conn.execute("UPDATE import_batches SET undone_at=datetime('now') WHERE id=?", (int(batch_id),))
    conn.commit()
    return {"status": "undone", "batch_id": int(batch_id), "source": row[0], "removed": n, "total": _r(total)}
