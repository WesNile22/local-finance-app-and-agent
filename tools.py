"""Tool definitions (OpenAI-compatible function schemas) and dispatch.

Read tools run freely. WRITE_TOOLS change the database and must be confirmed
by you before they run (agent.py asks y/N).
"""
from __future__ import annotations

from urllib.parse import urlencode

import calc
import exporter
import importer
from tracing import traceable

_OVERRIDE = {
    "type": "object",
    "properties": {
        "target": {"type": "string", "enum": ["expense", "gross_income", "net_income", "retirement_contrib"]},
        "target_name": {"type": "string", "description": "Category name (for expense) or earner label (me/spouse)"},
        "op": {"type": "string", "enum": ["set", "delta", "remove"],
               "description": "set = new monthly value, delta = add/subtract, remove = set to zero"},
        "value": {"type": "number", "description": "Monthly dollars. Omit for remove."},
    },
    "required": ["target", "target_name", "op"],
}
_SCENARIO = {"type": "string", "description": "Saved scenario name. Omit for Baseline (current numbers)."}


def _fn(name, description, properties=None, required=None):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties or {}, "required": required or []}}}


TOOLS = [
    _fn("list_categories", "List expense categories (spreadsheet columns) and earner labels."),
    _fn("list_scenarios", "List saved scenarios and what each one changes."),
    _fn("get_scenario_summary",
        "Monthly totals and ratios for one scenario: sum, sum minus childcare, minimum monthly debt, "
        "gross income, debts plus daycare, DTI, DTI excluding childcare, house DTI, net income, surplus, "
        "retirement contributions, and every category amount.",
        {"scenario": _SCENARIO}),
    _fn("compare_scenarios", "Side-by-side comparison of saved scenarios against Baseline, with changes.",
        {"scenarios": {"type": "array", "items": {"type": "string"}}}, ["scenarios"]),
    _fn("what_if", "Calculate a hypothetical without saving it. Use for quick 'what if' questions.",
        {"overrides": {"type": "array", "items": _OVERRIDE},
         "base_scenario": {"type": "string", "description": "Apply changes on top of this saved scenario. Omit for Baseline."}},
        ["overrides"]),
    _fn("create_scenario", "Save a named scenario. Only when the user asks to save one. Requires user confirmation.",
        {"name": {"type": "string"}, "description": {"type": "string"},
         "overrides": {"type": "array", "items": _OVERRIDE}},
        ["name", "overrides"]),
    _fn("add_entry", "Log actual spending. Requires user confirmation.",
        {"entry_date": {"type": "string", "description": "YYYY-MM-DD"},
         "category": {"type": "string", "description": "Exact category name from list_categories"},
         "amount": {"type": "number", "description": "Positive dollars"},
         "precision": {"type": "string", "enum": ["exact", "rough"],
                       "description": "rough if the user said about/roughly/~/like; otherwise exact"},
         "note": {"type": "string", "description": "Short note, e.g. the store"}},
        ["entry_date", "category", "amount", "precision"]),
    _fn("spending_by_category", "Actual logged spending between two dates (inclusive), by category.",
        {"start_date": {"type": "string", "description": "YYYY-MM-DD"},
         "end_date": {"type": "string", "description": "YYYY-MM-DD"},
         "category": {"type": "string", "description": "Optional single category"}},
        ["start_date", "end_date"]),
    _fn("budget_vs_actual", "Budget (baseline monthly amounts) versus actual logged spending for one month.",
        {"month": {"type": "string", "description": "YYYY-MM"}, "scenario": _SCENARIO}, ["month"]),
    _fn("run_monte_carlo",
        "Simulate retirement outcomes. Returns probability money lasts and balance percentiles. "
        "Uses current investment balances and the scenario's retirement contributions. Inflation-adjusted dollars.",
        {"years_to_retirement": {"type": "integer"}, "retirement_years": {"type": "integer"},
         "annual_spending": {"type": "number", "description": "Yearly spending in retirement, today's dollars"},
         "scenario": _SCENARIO,
         "expected_real_return": {"type": "number", "description": "Default 0.05"},
         "volatility": {"type": "number", "description": "Default 0.15"},
         "extra_monthly_contribution": {"type": "number", "description": "Default 0"}},
        ["years_to_retirement", "retirement_years", "annual_spending"]),
    _fn("get_pending_import",
        "Rows of the statement or receipt the user is reviewing right now (not saved yet), with row numbers, "
        "categories and flags such as unsure or possible duplicate."),
    _fn("update_pending_import",
        "Change the import the user is reviewing: set a category, or include/exclude rows. Pick rows by text in the "
        "description (match) or by row numbers. Saves nothing; the user still presses Import.",
        {"changes": {"type": "array", "items": {"type": "object", "properties": {
            "match": {"type": "string", "description": "Text in the description, e.g. 'costco'"},
            "rows": {"type": "array", "items": {"type": "integer"}, "description": "Row numbers from get_pending_import"},
            "category": {"type": "string", "description": "Exact category name"},
            "include": {"type": "boolean", "description": "false to leave the row out of the import"}}}},
         "remember": {"type": "boolean", "description": "true when the user wants these merchant categories remembered"}},
        ["changes"]),
    _fn("prepare_export",
        "Make a downloadable file. kinds: spending (entries plus totals by category for a month or year), budget "
        "(budget vs. actual), scenarios (the scenario grid), entries (every entry ever), backup (everything, for "
        "restoring later). The app builds the file; the user clicks Download.",
        {"kind": {"type": "string", "enum": ["spending", "budget", "scenarios", "entries", "backup"]},
         "month": {"type": "string", "description": "YYYY-MM, for spending or budget"},
         "year": {"type": "integer", "description": "A whole year instead of a month"},
         "format": {"type": "string", "enum": ["xlsx", "csv", "json"], "description": "Default xlsx (csv for entries, json for backup)"}},
        ["kind"]),
    _fn("undo_import",
        "Remove every entry added by a document import. Omit batch_id for the most recent import. Requires user confirmation.",
        {"batch_id": {"type": "integer"}}),
]

_IMPL = {
    "list_categories": calc.list_categories,
    "list_scenarios": calc.list_scenarios,
    "get_scenario_summary": calc.get_scenario_summary,
    "compare_scenarios": calc.compare_scenarios,
    "what_if": calc.what_if,
    "create_scenario": lambda conn, name, overrides, description="": calc.create_scenario(conn, name, description, overrides),
    "add_entry": calc.add_entry,
    "spending_by_category": calc.spending_by_category,
    "budget_vs_actual": calc.budget_vs_actual,
    "run_monte_carlo": calc.monte_carlo,
    "get_pending_import": lambda conn: importer.pending_for_model(conn),
    "update_pending_import": lambda conn, changes, remember=None: importer.update_for_model(conn, changes, remember),
    "prepare_export": lambda conn, kind, month=None, year=None, format=None: export_preview(conn, kind, month, year, format),
    "undo_import": calc.undo_import,
}
WRITE_TOOLS = {"create_scenario", "add_entry", "undo_import"}


def export_preview(conn, kind, month=None, year=None, fmt=None) -> dict:
    spec = exporter.build(conn, kind, month, year, fmt)
    query = urlencode({k: v for k, v in (("month", month), ("year", year), ("format", spec["format"])) if v})
    return exporter.preview(spec, f"/api/export/{kind}?{query}")
assert set(_IMPL) == {t["function"]["name"] for t in TOOLS}


def dispatch(conn, name: str, args: dict) -> dict:
    return _run_tool(conn, name, args, langsmith_extra={"name": name})


@traceable(run_type="tool", process_inputs=lambda i: {"args": i.get("args")})
def _run_tool(conn, name: str, args: dict) -> dict:
    fn = _IMPL.get(name)
    if fn is None:
        return {"error": f"Unknown tool '{name}'"}
    if not isinstance(args, dict):
        return {"error": "arguments must be a JSON object"}
    args = {k: v for k, v in args.items() if v is not None}
    try:
        return fn(conn, **args)
    except calc.FinanceError as e:
        return {"error": str(e)}
    except TypeError as e:
        return {"error": f"Bad arguments for {name}: {e}"}


def describe_write(name: str, args: dict) -> str:
    if name == "add_entry":
        tag = "~" if args.get("precision") == "rough" else ""
        note = f" ({args['note']})" if args.get("note") else ""
        return f"Log {tag}${float(args.get('amount', 0)):,.2f} to {args.get('category')} on {args.get('entry_date')}{note}"
    if name == "create_scenario":
        parts = [f"{o.get('target_name')} {o.get('target')}: {o.get('op')} {o.get('value', '')}".strip()
                 for o in args.get("overrides", [])]
        return f"Save scenario '{args.get('name')}': " + "; ".join(parts)
    if name == "undo_import":
        which = f"import #{args['batch_id']}" if args.get("batch_id") else "your most recent import"
        return f"Undo {which}: remove every entry it added"
    return f"{name} {args}"
