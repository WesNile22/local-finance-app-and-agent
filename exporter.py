"""Files you can download, and restoring from a backup.

Every file is built here by code from the database; the assistant can only ask for one. Files are made in memory
and handed to the browser, which saves them (usually to Downloads). Every name starts with "household-" so one
rule can keep other tools, such as AI coding assistants or sync clients, away from them.
"""
from __future__ import annotations

import csv
import io
import json
import os
import threading
import uuid
from datetime import date, datetime
from pathlib import Path

import calc

KINDS = ("spending", "budget", "scenarios", "entries", "backup")
FORMATS = {"spending": ("xlsx", "csv"), "budget": ("xlsx", "csv"), "scenarios": ("xlsx", "csv"),
           "entries": ("csv", "xlsx"), "backup": ("json",)}
MIME = {"xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "csv": "text/csv; charset=utf-8",
        "json": "application/json"}
BACKUP_FORMAT = "household-finance-backup"
BACKUP_VERSION = 1
MAX_BACKUP_BYTES = 20 * 1024 * 1024
KINDS_OF_CATEGORY = {"housing_debt", "debt", "utility", "living", "childcare", "insurance", "pet", "other"}
ACCOUNT_TYPES = {"retirement", "taxable", "hsa", "cash", "other"}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]


# ---------- periods ----------

def _period(month: str | None, year: int | str | None) -> dict:
    if month and year:
        raise calc.FinanceError("Pick a month or a year, not both")
    if year:
        try:
            y = int(year)
        except (TypeError, ValueError):
            raise calc.FinanceError("year must be a number like 2026")
        if not 1900 <= y <= 2200:
            raise calc.FinanceError("year looks wrong")
        return {"start": f"{y}-01-01", "end": f"{y}-12-31", "label": str(y), "title": str(y), "months": 12,
                "month_list": [f"{y}-{m:02d}" for m in range(1, 13)]}
    if not month:
        month = date.today().strftime("%Y-%m")
    try:
        y, m = (int(p) for p in str(month).split("-"))
        date(y, m, 1)
    except (ValueError, AttributeError):
        raise calc.FinanceError(f"month must be YYYY-MM, got '{month}'")
    end = (date(y + (m == 12), m % 12 + 1, 1).toordinal() - 1)
    return {"start": f"{y}-{m:02d}-01", "end": date.fromordinal(end).isoformat(), "label": f"{y}-{m:02d}",
            "title": f"{MONTHS[m - 1]} {y}", "months": 1, "month_list": [f"{y}-{m:02d}"]}


# ---------- building exports ----------

def build(conn, kind: str, month: str | None = None, year: int | str | None = None, fmt: str | None = None) -> dict:
    if kind not in KINDS:
        raise calc.FinanceError(f"Unknown export '{kind}'. Choose one of: {', '.join(KINDS)}")
    fmt = (fmt or FORMATS[kind][0]).lower()
    if fmt not in FORMATS[kind]:
        raise calc.FinanceError(f"A {kind} export can be {' or '.join(FORMATS[kind])}")
    today = date.today().isoformat()
    if kind == "backup":
        data = backup_data(conn)
        c = summarize_backup(data["data"])
        return {"kind": kind, "format": "json", "filename": f"household-backup-{today}.json", "backup": data,
                "summary": f"Everything: {c['categories']} categories, {c['entries']} entries, {c['scenarios']} scenarios, "
                           f"{c['accounts']} accounts, {c['merchant_rules']} remembered merchants",
                "sheets": [{"name": "Contents", "columns": ["Item", "Count"], "rows": [[k.replace("_", " ").capitalize(), v] for k, v in c.items()]}]}
    if kind == "scenarios":
        sheet = _scenario_sheet(conn)
        n = len(sheet["columns"]) - 1
        return {"kind": kind, "format": fmt, "filename": f"household-scenarios-{today}.{fmt}", "sheets": [sheet],
                "summary": f"{n} scenarios side by side, monthly amounts"}
    if kind == "entries":
        rows = _entry_rows(conn, None, None)
        return {"kind": kind, "format": fmt, "filename": f"household-entries-all-{today}.{fmt}",
                "sheets": [{"name": "Entries", "columns": ["Date", "Category", "Description", "Amount", "Precision"], "rows": rows}],
                "summary": f"Every entry you've logged: {len(rows)} rows"}
    p = _period(month, year)
    budget_sheet = _budget_sheet(conn, p)
    if kind == "budget":
        return {"kind": kind, "format": fmt, "filename": f"household-budget-{p['label']}.{fmt}", "sheets": [budget_sheet],
                "summary": f"Budget vs. actual for {p['title']}, one row per category"}
    rows = _entry_rows(conn, p["start"], p["end"])
    total = calc._r(sum(r[3] for r in rows))
    sheets = [{"name": "Entries", "columns": ["Date", "Category", "Description", "Amount", "Precision"], "rows": rows}]
    if fmt == "xlsx":
        sheets.append(budget_sheet | {"name": "By category"})
    return {"kind": kind, "format": fmt, "filename": f"household-spending-{p['label']}.{fmt}", "sheets": sheets,
            "summary": f"{p['title']}: {len(rows)} entries totalling ${total:,.2f}" + (", plus totals by category with your budget" if fmt == "xlsx" else "")}


def _entry_rows(conn, start, end) -> list[list]:
    sql = ("SELECT x.entry_date, c.name, COALESCE(x.note, ''), x.amount, x.precision FROM entries x "
           "JOIN categories c ON c.id = x.category_id")
    params = []
    if start:
        sql += " WHERE x.entry_date BETWEEN ? AND ?"
        params = [start, end]
    sql += " ORDER BY x.entry_date, x.id"
    return [[d, c, n, calc._r(a), p] for d, c, n, a, p in conn.execute(sql, params)]


def _budget_sheet(conn, p) -> dict:
    state = calc.load_baseline(conn)
    actual = calc.spending_by_category(conn, p["start"], p["end"])["by_category"]
    rows = []
    for c, monthly in state["expenses"].items():
        budget = calc._r(monthly * p["months"])
        a = actual.get(c, 0.0)
        freq = state["categories"][c].get("frequency", "monthly")
        rows.append([c, freq, budget, calc._r(a), calc._r(budget - a), round(a / budget, 4) if budget else None])
    tb, ta = sum(r[2] for r in rows), sum(r[3] for r in rows)
    rows.append(["Total", "", calc._r(tb), calc._r(ta), calc._r(tb - ta), round(ta / tb, 4) if tb else None])
    return {"name": "Budget vs actual", "columns": ["Category", "How often", "Budget", "Actual", "Left", "Used"], "rows": rows,
            "percent_columns": [5]}


def _scenario_sheet(conn) -> dict:
    names = [s["name"] for s in calc.list_scenarios(conn)["scenarios"]]
    sums = [calc.get_scenario_summary(conn, n) for n in names]
    metrics = [("Gross income", "gross_monthly_income"), ("Take-home", "net_monthly_income"), ("Total expenses", "sum"),
               ("Minimum debt", "minimum_monthly_debt"), ("Debts + childcare", "debts_plus_daycare"), ("DTI", "dti"),
               ("DTI excl. childcare", "dti_excl_childcare"), ("House DTI", "house_dti"),
               ("Surplus", "monthly_surplus_after_expenses"), ("Retirement contributions", "retirement_contrib_monthly")]
    rows = [[label] + [s[key] for s in sums] for label, key in metrics]
    rows += [[c] + [s["expenses_by_category"][c] for s in sums] for c in sums[0]["expenses_by_category"]]
    return {"name": "Scenarios", "columns": ["Monthly"] + names, "rows": rows, "percent_rows": [5, 6, 7]}


# ---------- rendering ----------

def render(spec: dict) -> bytes:
    fmt = spec["format"]
    if fmt == "json":
        return json.dumps(spec["backup"], indent=1).encode()
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        sheet = spec["sheets"][0]
        w.writerow(sheet["columns"])
        for r in sheet["rows"]:
            w.writerow([_csv_safe(v) for v in r])
        return buf.getvalue().encode("utf-8-sig")
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    wb.remove(wb.active)
    for sheet in spec["sheets"]:
        ws = wb.create_sheet(sheet["name"][:31])
        ws.append(sheet["columns"])
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for r in sheet["rows"]:
            ws.append([_csv_safe(v) for v in r])
        pct_cols, pct_rows = set(sheet.get("percent_columns", [])), set(sheet.get("percent_rows", []))
        for i, row in enumerate(ws.iter_rows(min_row=2), start=0):
            for j, cell in enumerate(row):
                if isinstance(cell.value, (int, float)):
                    cell.number_format = "0.0%" if (j in pct_cols or i in pct_rows) else "#,##0.00"
        for j, col in enumerate(sheet["columns"]):
            width = max([len(str(col))] + [len(str(r[j])) for r in sheet["rows"][:500] if j < len(r)])
            ws.column_dimensions[ws.cell(row=1, column=j + 1).column_letter].width = min(48, width + 3)
        ws.freeze_panes = "B2" if sheet["name"] == "Scenarios" else "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _csv_safe(v):
    """Stop spreadsheet apps from treating imported text like '=HYPERLINK(...)' as a formula."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def preview(spec: dict, url: str) -> dict:
    alt = [f for f in FORMATS[spec["kind"]] if f != spec["format"]]
    return {"kind": spec["kind"], "filename": spec["filename"], "format": spec["format"], "summary": spec["summary"], "url": url,
            "alt_formats": alt,
            "sheets": [{"name": s["name"], "columns": s["columns"], "rows": s["rows"][:4], "total_rows": len(s["rows"])}
                       for s in spec["sheets"]]}


# ---------- backup ----------

def backup_data(conn) -> dict:
    calc.ensure_schema(conn)
    calc._ensure_rules_table(conn)
    cats = [{"name": n, "kind": k, "min_debt": bool(md), "housing": bool(hs), "amount": calc._r(m if pa is None else pa),
             "frequency": fq or "monthly", "payoff_month": po}
            for n, k, md, hs, m, pa, fq, po in conn.execute(
                "SELECT c.name, c.kind, c.is_min_debt, c.is_housing, COALESCE(b.monthly_amount,0), b.period_amount, b.frequency, "
                "b.payoff_month FROM categories c LEFT JOIN baseline_expenses b ON b.category_id=c.id ORDER BY c.sort_order, c.id")]
    earners = [{"label": l, "gross_monthly": g, "net_monthly": n, "retirement_contrib_monthly": r}
               for l, g, n, r in conn.execute("SELECT e.label, i.gross_monthly, i.net_monthly, i.retirement_contrib_monthly "
                                               "FROM earners e JOIN baseline_income i ON i.earner_id=e.id ORDER BY e.id")]
    accounts = [{"name": n, "type": t, "balance": b, "as_of": a}
                for n, t, b, a in conn.execute("SELECT name, account_type, balance, as_of FROM investment_accounts ORDER BY id")]
    scenarios = []
    for sid, name, desc in conn.execute("SELECT id, name, description FROM scenarios ORDER BY id").fetchall():
        scenarios.append({"name": name, "description": desc or "", "overrides": [
            {"target": t, "target_name": tn, "op": op, "value": v}
            for t, tn, op, v in conn.execute("SELECT target, target_name, op, value FROM scenario_overrides WHERE scenario_id=? ORDER BY id", (sid,))]})
    entries = [{"date": d, "category": c, "amount": a, "precision": p, "note": n}
               for d, c, a, p, n in conn.execute("SELECT x.entry_date, c.name, x.amount, x.precision, x.note FROM entries x "
                                                 "JOIN categories c ON c.id=x.category_id ORDER BY x.entry_date, x.id")]
    rules = [{"merchant_key": k, "category": c} for k, c in conn.execute(
        "SELECT r.merchant_key, c.name FROM merchant_rules r JOIN categories c ON c.id=r.category_id ORDER BY r.merchant_key")]
    return {"format": BACKUP_FORMAT, "version": BACKUP_VERSION, "created_at": datetime.now().isoformat(timespec="seconds"),
            "data": {"categories": cats, "earners": earners, "accounts": accounts, "scenarios": scenarios,
                     "entries": entries, "merchant_rules": rules}}


def summarize_backup(data: dict) -> dict:
    return {k: len(data.get(k, [])) for k in ("categories", "earners", "accounts", "scenarios", "entries", "merchant_rules")}


def _num(v, what, minimum=0.0, allow_none=False):
    if v is None and allow_none:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise calc.FinanceError(f"{what} must be a number")
    if v < minimum:
        raise calc.FinanceError(f"{what} can't be below {minimum}")
    return float(v)


def _text(v, what, max_len=200, allow_empty=False):
    if not isinstance(v, str) or (not allow_empty and not v.strip()):
        raise calc.FinanceError(f"{what} must be text")
    return v.strip()[:max_len]


def validate_backup(obj) -> dict:
    """Check a backup completely before anything is touched. Returns clean data or raises FinanceError."""
    if not isinstance(obj, dict) or obj.get("format") != BACKUP_FORMAT:
        raise calc.FinanceError("This file isn't a Household Finance backup")
    if obj.get("version") != BACKUP_VERSION:
        raise calc.FinanceError("This backup was made by a newer or unknown version of the app")
    d = obj.get("data")
    if not isinstance(d, dict):
        raise calc.FinanceError("The backup has no data section")
    for key in ("categories", "earners", "accounts", "scenarios", "entries", "merchant_rules"):
        if not isinstance(d.get(key, []), list):
            raise calc.FinanceError(f"'{key}' in the backup must be a list")
    if len(d.get("entries", [])) > 200_000:
        raise calc.FinanceError("The backup has too many entries")
    cats, names = [], set()
    for i, c in enumerate(d.get("categories", []), 1):
        if not isinstance(c, dict):
            raise calc.FinanceError(f"category {i} is malformed")
        name = _text(c.get("name"), f"category {i} name", 60)
        if name.lower() in names:
            raise calc.FinanceError(f"category '{name}' appears twice")
        names.add(name.lower())
        if c.get("kind") not in KINDS_OF_CATEGORY:
            raise calc.FinanceError(f"category '{name}' has an unknown kind")
        freq = c.get("frequency") or "monthly"
        if freq not in calc.PERIODS:
            raise calc.FinanceError(f"category '{name}' has an unknown frequency")
        po = c.get("payoff_month")
        if po is not None:
            try:
                y, m = (int(x) for x in str(po).split("-"))
                date(y, m, 1)
            except ValueError:
                raise calc.FinanceError(f"category '{name}' has a bad payoff month")
        cats.append({"name": name, "kind": c["kind"], "min_debt": bool(c.get("min_debt")), "housing": bool(c.get("housing")),
                     "amount": _num(c.get("amount", 0), f"amount for {name}"), "frequency": freq, "payoff_month": po})
    if not cats:
        raise calc.FinanceError("The backup has no categories")
    cat_lookup = {c["name"].lower(): c["name"] for c in cats}
    earners, labels = [], set()
    for i, e in enumerate(d.get("earners", []), 1):
        if not isinstance(e, dict):
            raise calc.FinanceError(f"earner {i} is malformed")
        label = _text(e.get("label"), f"earner {i} label", 40)
        if label.lower() in labels:
            raise calc.FinanceError(f"earner '{label}' appears twice")
        labels.add(label.lower())
        earners.append({"label": label, "gross_monthly": _num(e.get("gross_monthly"), f"{label} gross income"),
                        "net_monthly": _num(e.get("net_monthly"), f"{label} take-home", allow_none=True),
                        "retirement_contrib_monthly": _num(e.get("retirement_contrib_monthly", 0), f"{label} retirement contribution")})
    accounts, acct_names = [], set()
    for i, a in enumerate(d.get("accounts", []), 1):
        if not isinstance(a, dict) or a.get("type") not in ACCOUNT_TYPES:
            raise calc.FinanceError(f"account {i} is malformed")
        name = _text(a.get("name"), f"account {i} name", 80)
        if name.lower() in acct_names:
            raise calc.FinanceError(f"account '{name}' appears twice")
        acct_names.add(name.lower())
        accounts.append({"name": name, "type": a["type"], "balance": _num(a.get("balance"), f"{name} balance", minimum=-1e12),
                         "as_of": calc._parse_date(a.get("as_of"), f"{name} as-of date")})
    scenarios, scen_names = [], set()
    for i, s in enumerate(d.get("scenarios", []), 1):
        if not isinstance(s, dict) or not isinstance(s.get("overrides"), list):
            raise calc.FinanceError(f"scenario {i} is malformed")
        name = _text(s.get("name"), f"scenario {i} name", 80)
        if name.lower() in scen_names or name.lower() == calc.BASELINE.lower():
            raise calc.FinanceError(f"scenario name '{name}' can't be used")
        scen_names.add(name.lower())
        ovs = []
        for o in s["overrides"]:
            if not isinstance(o, dict) or o.get("target") not in ("expense", "gross_income", "net_income", "retirement_contrib") \
                    or o.get("op") not in ("set", "delta", "remove"):
                raise calc.FinanceError(f"scenario '{name}' has a malformed change")
            tn = str(o.get("target_name", ""))
            if o["target"] == "expense":
                if tn.lower() not in cat_lookup:
                    raise calc.FinanceError(f"scenario '{name}' refers to unknown category '{tn}'")
                tn = cat_lookup[tn.lower()]
            elif tn.lower() not in labels:
                raise calc.FinanceError(f"scenario '{name}' refers to unknown earner '{tn}'")
            val = None if o["op"] == "remove" else _num(o.get("value"), f"a value in scenario '{name}'", minimum=-1e9)
            ovs.append({"target": o["target"], "target_name": tn, "op": o["op"], "value": val})
        scenarios.append({"name": name, "description": str(s.get("description") or "")[:200], "overrides": ovs})
    entries = []
    for i, e in enumerate(d.get("entries", []), 1):
        if not isinstance(e, dict):
            raise calc.FinanceError(f"entry {i} is malformed")
        cat = str(e.get("category", "")).lower()
        if cat not in cat_lookup:
            raise calc.FinanceError(f"entry {i} has unknown category '{e.get('category')}'")
        amt = _num(e.get("amount"), f"entry {i} amount")
        if amt <= 0:
            raise calc.FinanceError(f"entry {i} amount must be positive")
        prec = e.get("precision") or "exact"
        if prec not in ("exact", "rough"):
            raise calc.FinanceError(f"entry {i} precision must be exact or rough")
        note = e.get("note")
        entries.append({"date": calc._parse_date(e.get("date"), f"entry {i} date"), "category": cat_lookup[cat], "amount": amt,
                        "precision": prec, "note": None if note in (None, "") else str(note)[:200]})
    rule_map = {}
    for r in d.get("merchant_rules", []):
        if isinstance(r, dict) and str(r.get("category", "")).lower() in cat_lookup and isinstance(r.get("merchant_key"), str):
            rule_map[r["merchant_key"][:80]] = cat_lookup[r["category"].lower()]
    rules = [{"merchant_key": k, "category": c} for k, c in rule_map.items()]
    return {"categories": cats, "earners": earners, "accounts": accounts, "scenarios": scenarios, "entries": entries,
            "merchant_rules": rules}


_restores: dict[str, dict] = {}
_rlock = threading.Lock()


def restore_preview(conn, raw: bytes, source: str) -> dict:
    if len(raw) > MAX_BACKUP_BYTES:
        raise calc.FinanceError("That backup is over 20 MB")
    try:
        obj = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise calc.FinanceError("That file isn't valid JSON")
    data = validate_backup(obj)
    rid = uuid.uuid4().hex[:12]
    with _rlock:
        _restores.clear()
        _restores[rid] = {"data": data, "created_at": obj.get("created_at"), "source": source}
    current = summarize_backup(backup_data(conn)["data"])
    return {"kind": "restore", "restore_id": rid, "source": source, "created_at": obj.get("created_at"),
            "backup": summarize_backup(data), "current": current}


def restore(conn, rid: str, backups_dir: Path) -> dict:
    with _rlock:
        pending = _restores.get(rid)
    if not pending:
        raise calc.FinanceError("That restore has expired. Drop the backup file again.")
    data = pending["data"]
    # Safety copy of what's there now, next to the database (your private data folder).
    backups_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(backups_dir, 0o700)
    except OSError:
        pass
    safety = backups_dir / f"household-backup-before-restore-{datetime.now():%Y%m%d-%H%M%S}.json"
    fd = os.open(safety, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(backup_data(conn), f, indent=1)
    calc.ensure_schema(conn)
    calc._ensure_rules_table(conn)
    try:
        for t in ("entries", "merchant_rules", "scenario_overrides", "scenarios", "baseline_expenses", "categories",
                  "baseline_income", "earners", "investment_accounts", "import_batches"):
            conn.execute(f"DELETE FROM {t}")
        ids = {}
        for i, c in enumerate(data["categories"]):
            cid = conn.execute("INSERT INTO categories(name, kind, is_min_debt, is_housing, sort_order) VALUES (?,?,?,?,?)",
                               (c["name"], c["kind"], int(c["min_debt"]), int(c["housing"]), i)).lastrowid
            ids[c["name"]] = cid
            conn.execute("INSERT INTO baseline_expenses(category_id, monthly_amount, payoff_month, frequency, period_amount) "
                         "VALUES (?,?,?,?,?)", (cid, calc.to_monthly(c["amount"], c["frequency"]), c["payoff_month"],
                                                c["frequency"], c["amount"]))
        for e in data["earners"]:
            eid = conn.execute("INSERT INTO earners(label) VALUES (?)", (e["label"],)).lastrowid
            conn.execute("INSERT INTO baseline_income(earner_id, gross_monthly, net_monthly, retirement_contrib_monthly) "
                         "VALUES (?,?,?,?)", (eid, e["gross_monthly"], e["net_monthly"], e["retirement_contrib_monthly"]))
        for a in data["accounts"]:
            conn.execute("INSERT INTO investment_accounts(name, account_type, balance, as_of) VALUES (?,?,?,?)",
                         (a["name"], a["type"], a["balance"], a["as_of"]))
        for s in data["scenarios"]:
            sid = conn.execute("INSERT INTO scenarios(name, description) VALUES (?,?)", (s["name"], s["description"])).lastrowid
            for o in s["overrides"]:
                conn.execute("INSERT INTO scenario_overrides(scenario_id, target, target_name, op, value) VALUES (?,?,?,?,?)",
                             (sid, o["target"], o["target_name"], o["op"], o["value"]))
        conn.executemany("INSERT INTO entries(entry_date, category_id, amount, precision, note) VALUES (?,?,?,?,?)",
                         [(e["date"], ids[e["category"]], e["amount"], e["precision"], e["note"]) for e in data["entries"]])
        conn.executemany("INSERT INTO merchant_rules(merchant_key, category_id) VALUES (?,?)",
                         [(r["merchant_key"], ids[r["category"]]) for r in data["merchant_rules"]])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    with _rlock:
        _restores.pop(rid, None)
    return {"status": "restored", "counts": summarize_backup(data), "safety_copy": str(safety)}
