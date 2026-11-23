"""Import review, undo, exports, and backup/restore.

    python evals/test_export.py
"""
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import calc  # noqa: E402
import exporter  # noqa: E402
import importer  # noqa: E402
from seed_synthetic import make  # noqa: E402
from tools import dispatch  # noqa: E402

CSV = b"""Date,Description,Amount
10/01/2026,METRO ELECTRIC CO,-138.20
10/02/2026,NORTHSIDE MARKET #204,-96.15
10/03/2026,COSTCO WHSE #512,-214.88
10/05/2026,PAYMENT THANK YOU,600.00
"""


def fake_llm(messages):
    lines = messages[-1]["content"].splitlines()
    pick = {"metro": "Electric", "northside": "Groceries", "costco": "Misc"}
    return {"items": [{"i": int(l.split(" | ")[0]), "category": next((v for k, v in pick.items() if k in l.lower()), "Misc"),
                       "confidence": 0.5 if "costco" in l.lower() else 0.9} for l in lines]}


def count(conn):
    return conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]


def review(conn):
    return importer.store_pending(importer.parse_upload(conn, "oct.csv", CSV, fake_llm), "oct.csv")


def test_review_edit_commit_and_undo():
    conn = make(":memory:")
    calc.add_entry(conn, "2026-10-02", "Groceries", 96.15, "exact")   # makes Northside a duplicate
    before = count(conn)
    v = review(conn)
    s = v["summary"]
    assert (s["rows"], s["selected"], s["skipped"], s["duplicates"], s["unsure"]) == (4, 2, 1, 1, 1)
    # the assistant's tool: fix Costco by text match and keep remembering
    out = dispatch(conn, "update_pending_import", {"changes": [{"match": "costco", "category": "groceries"}], "remember": True})
    assert out["changed_rows"] == [2] and out["summary"]["unsure"] == 0 and "not saved" in out["status"]
    assert count(conn) == before                       # nothing saved by editing
    assert dispatch(conn, "get_pending_import", {})["rows"][2]["category"] == "Groceries"
    done = importer.commit_pending(conn, v["id"])
    assert done["count"] == 2 and done["total"] == 353.08 and count(conn) == before + 2
    assert any(b["category"] == "Groceries" for b in done["budgets"])
    assert calc.merchant_rules(conn)["costco whse"] == "Groceries"
    undone = calc.undo_import(conn, done["batch_id"])
    assert undone["removed"] == 2 and count(conn) == before
    try:
        calc.undo_import(conn, done["batch_id"])
        assert False
    except calc.FinanceError:
        pass
    try:
        importer.commit_pending(conn, v["id"])          # a review can only be committed once
        assert False
    except calc.FinanceError:
        pass


def test_review_rules():
    conn = make(":memory:")
    v = review(conn)
    out = importer.update_pending(conn, v["id"], [{"match": "payment", "include": True}, {"match": "nothing like this", "category": "Fuel"}])
    assert out["summary"]["selected"] == 3 and out["unmatched"] == ["nothing like this"]   # skipped rows stay out
    try:
        importer.update_pending(conn, v["id"], [{"rows": [0], "category": "Lottery"}])
        assert False
    except calc.FinanceError:
        pass
    importer.update_pending(conn, v["id"], [{"rows": [0], "include": False}])
    assert importer.commit_pending(conn, v["id"])["count"] == 2
    newer = review(conn)
    assert importer.get_pending()["id"] == newer["id"]   # one review at a time


def test_undo_last_import_through_the_tool():
    conn = make(":memory:")
    before = count(conn)
    v = review(conn)
    importer.commit_pending(conn, v["id"])
    out = dispatch(conn, "undo_import", {})
    assert out["status"] == "undone" and count(conn) == before
    assert "no import to undo" in dispatch(conn, "undo_import", {})["error"]


def test_exports_build_and_render():
    conn = make(":memory:")
    from openpyxl import load_workbook
    sp = exporter.build(conn, "spending", month="2026-09")
    assert sp["filename"] == "household-spending-2026-09.xlsx" and [s["name"] for s in sp["sheets"]] == ["Entries", "By category"]
    total = calc.spending_by_category(conn, "2026-09-01", "2026-09-30")["total"]
    assert round(sum(r[3] for r in sp["sheets"][0]["rows"]), 2) == total
    wb = load_workbook(io.BytesIO(exporter.render(sp)))
    assert wb.sheetnames == ["Entries", "By category"] and wb["Entries"]["A1"].value == "Date"
    yearly = exporter.build(conn, "budget", year=2026)
    groceries = [r for r in yearly["sheets"][0]["rows"] if r[0] == "Groceries"][0]
    assert groceries[2] == 1100 * 12
    csv_bytes = exporter.render(exporter.build(conn, "spending", month="2026-09", fmt="csv"))
    assert csv_bytes.decode("utf-8-sig").startswith("Date,Category,Description,Amount,Precision")
    sc = exporter.build(conn, "scenarios")
    assert sc["sheets"][0]["columns"][:2] == ["Monthly", "Baseline"] and len(sc["sheets"][0]["columns"]) == 5
    assert exporter.build(conn, "entries")["filename"].startswith("household-entries-all-")
    for bad in (("taxes", {}), ("spending", {"month": "2026-13"}), ("backup", {"fmt": "xlsx"}), ("spending", {"month": "2026-09", "year": 2026})):
        try:
            exporter.build(conn, bad[0], **bad[1])
            assert False, bad
        except calc.FinanceError:
            pass
    assert dispatch(conn, "prepare_export", {"kind": "spending", "month": "2026-09"})["filename"] == "household-spending-2026-09.xlsx"


def test_formula_like_text_is_neutralised():
    conn = make(":memory:")
    calc.add_entry(conn, "2026-09-10", "Misc", 5, "exact", '=HYPERLINK("http://x","y")')
    rows = exporter.build(conn, "spending", month="2026-09", fmt="csv")
    assert "'=HYPERLINK" in exporter.render(rows).decode("utf-8-sig")


def test_backup_restore_round_trip_with_safety_copy():
    src = make(":memory:")
    calc.save_setup(src, [dict(c, amount=c["amount"] + (5 if c["name"] == "Pet" else 0)) for c in calc.get_setup(src)["categories"]],
                    calc.get_setup(src)["earners"])
    raw = exporter.render(exporter.build(src, "backup"))
    dst = make(":memory:")
    calc.add_entry(dst, "2026-11-01", "Gym", 1, "exact", "will be replaced")
    pv = exporter.restore_preview(dst, raw, "household-backup.json")
    assert pv["backup"]["entries"] == count(src) and pv["current"]["entries"] == count(dst)
    with tempfile.TemporaryDirectory() as d:
        out = exporter.restore(dst, pv["restore_id"], Path(d) / "backups")
        safety = Path(out["safety_copy"])
        assert safety.exists() and oct(safety.stat().st_mode)[-3:] == "600"
        assert json.loads(safety.read_text())["format"] == exporter.BACKUP_FORMAT
    assert calc.get_scenario_summary(dst) == calc.get_scenario_summary(src)
    assert count(dst) == count(src)
    assert [s["name"] for s in calc.list_scenarios(dst)["scenarios"]] == [s["name"] for s in calc.list_scenarios(src)["scenarios"]]
    assert {c["name"]: (c["amount"], c["frequency"]) for c in calc.get_setup(dst)["categories"]} == \
           {c["name"]: (c["amount"], c["frequency"]) for c in calc.get_setup(src)["categories"]}


def test_bad_backups_are_rejected_without_touching_data():
    conn = make(":memory:")
    before = count(conn)
    good = exporter.backup_data(make(":memory:"))
    cases = [b"not json", json.dumps({"format": "something else"}).encode(),
             json.dumps(dict(good, version=99)).encode()]
    broken = json.loads(json.dumps(good))
    broken["data"]["entries"][0]["category"] = "Unknown"
    cases.append(json.dumps(broken).encode())
    negative = json.loads(json.dumps(good))
    negative["data"]["entries"][0]["amount"] = -5
    cases.append(json.dumps(negative).encode())
    for raw in cases:
        try:
            exporter.restore_preview(conn, raw, "x.json")
            assert False, raw[:40]
        except calc.FinanceError:
            pass
    assert count(conn) == before
    try:
        exporter.restore(conn, "nope", Path(tempfile.gettempdir()))
        assert False
    except calc.FinanceError:
        pass


def test_tracing_turns_off_once_real_data_may_be_present():
    import os
    saved = {k: os.environ.get(k) for k in ("LANGSMITH_TRACING", "LANGSMITH_API_KEY", "FINANCE_DEMO", "LANGSMITH_ALLOW_REAL_DATA")}
    try:
        os.environ.update(LANGSMITH_TRACING="true", LANGSMITH_API_KEY="test-not-a-real-key", FINANCE_DEMO="1")
        os.environ.pop("LANGSMITH_ALLOW_REAL_DATA", None)
        import server
        import tracing
        from fastapi.testclient import TestClient
        tracing.configure(real_data=False)
        if not tracing.status()["enabled"]:
            return  # langsmith not installed here; nothing to check
        TestClient(server.app, base_url="http://localhost").post("/api/import/parse?filename=x.json", content=b"{}")
        assert not tracing.status()["enabled"]
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import tracing
        tracing.configure(real_data=True)


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)} passed")
