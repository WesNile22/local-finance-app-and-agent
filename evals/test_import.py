"""Document import: parsing, sign conventions, remembered rules, duplicates and atomic commit.

    python evals/test_import.py
"""
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import calc  # noqa: E402
import importer  # noqa: E402
from seed_synthetic import make  # noqa: E402

TODAY = date(2026, 11, 14)


def fake_llm(mapping, calls=None):
    """Answers classification prompts from {substring: category}; records how often it was asked."""
    def llm(messages):
        if calls is not None:
            calls.append(1)
        lines = messages[-1]["content"].splitlines()
        items = []
        for line in lines:
            i, desc = line.split(" | ", 1)
            cat = next((c for k, c in mapping.items() if k in desc.lower()), "nonexistent category")
            items.append({"i": int(i), "category": cat, "confidence": 0.9})
        return {"items": items}
    return llm


NEG_CSV = """Date,Description,Amount
10/03/2026,COSTCO WHSE #123,-180.00
10/04/2026,SHELL OIL 5512,-45.10
10/05/2026,AUTOPAY PAYMENT THANK YOU,500.00
10/06/2026,MYSTERY VENDOR,-12.00
"""
POS_CSV = """Transaction Date,Description,Amount
2026-10-03,COSTCO WHSE #123,180.00
2026-10-04,SHELL OIL 5512,45.10
2026-10-05,PAYMENT RECEIVED,-500.00
"""
DEBIT_CREDIT_CSV = """Date;Payee;Debit;Credit
2026-10-03;Costco;180.00;
2026-10-05;Paycheck;;3000.00
"""
MAP = {"costco": "Groceries", "shell": "Fuel", "payment": "Misc"}


def test_negative_amounts_are_spending_and_credits_are_skipped():
    out = importer.parse_upload(make(":memory:"), "stmt.csv", NEG_CSV.encode(), fake_llm(MAP), TODAY)
    rows = {r["description"]: r for r in out["rows"]}
    assert rows["COSTCO WHSE #123"]["amount"] == 180.0 and not rows["COSTCO WHSE #123"]["skipped"]
    assert rows["AUTOPAY PAYMENT THANK YOU"]["skipped"]
    assert rows["COSTCO WHSE #123"]["category"] == "Groceries"
    assert rows["MYSTERY VENDOR"]["category"] is None      # invalid model answer is not trusted


def test_positive_amounts_and_split_columns():
    out = importer.parse_upload(make(":memory:"), "a.csv", POS_CSV.encode(), fake_llm(MAP), TODAY)
    assert [bool(r["skipped"]) for r in out["rows"]] == [False, False, True]
    out = importer.parse_upload(make(":memory:"), "b.csv", DEBIT_CREDIT_CSV.encode(), fake_llm(MAP), TODAY)
    assert [(r["amount"], bool(r["skipped"])) for r in out["rows"]] == [(180.0, False), (3000.0, True)]


def test_rules_are_remembered_and_skip_the_model():
    conn = make(":memory:")
    first = importer.parse_upload(conn, "s.csv", NEG_CSV.encode(), fake_llm(MAP), TODAY)
    costco = [r for r in first["rows"] if r["description"].startswith("COSTCO")][0]
    calc.add_entries(conn, [{"date": costco["date"], "category": "groceries", "amount": costco["amount"],
                             "note": costco["description"], "remember_key": costco["key"]}])
    calls = []
    again = importer.parse_upload(conn, "s.csv", b"Date,Description,Amount\n10/20/2026,COSTCO WHSE #999,-20.00\n",
                                  fake_llm({}, calls), TODAY)
    assert again["rows"][0]["category"] == "Groceries" and again["rows"][0]["source"] == "rule" and not calls


def test_duplicates_are_flagged():
    conn = make(":memory:")
    calc.add_entry(conn, "2026-10-03", "groceries", 180.0, "exact")
    out = importer.parse_upload(conn, "s.csv", NEG_CSV.encode(), fake_llm(MAP), TODAY)
    flags = {r["description"]: r["duplicate"] for r in out["rows"]}
    assert flags["COSTCO WHSE #123"] and not flags["SHELL OIL 5512"]


def test_commit_is_atomic():
    conn = make(":memory:")
    before = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    good = {"date": "2026-10-03", "category": "Fuel", "amount": 10, "note": "x"}
    for bad in ({"date": "2026-10-03", "category": "nope", "amount": 5}, {"date": "bad", "category": "Fuel", "amount": 5},
                {"date": "2026-10-03", "category": "Fuel", "amount": -5}):
        try:
            calc.add_entries(conn, [good, bad])
            assert False
        except calc.FinanceError:
            pass
    assert conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == before
    assert calc.add_entries(conn, [good, dict(good, amount=2.5)])["total"] == 12.5


def test_statement_text_lines():
    text = ("Statement period Oct 2026\n10/03 COSTCO WHSE #123 SPRINGFIELD 180.00\n10/04 SHELL OIL 5512 $45.10\n"
            "10/05 PAYMENT THANK YOU -500.00\nTotal fees 0.00 this period\nOct 7 Netflix 15.49\n")
    rows = importer.parse_statement_text(text, TODAY)
    assert [(r["date"], r["amount"], bool(r["skipped"])) for r in rows] == [
        ("2026-10-03", 180.0, False), ("2026-10-04", 45.1, False), ("2026-10-05", 500.0, True), ("2026-10-07", 15.49, False)]


def test_image_goes_through_model_and_unreadable_date_defaults_to_today():
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
    llm = lambda m: ({"transactions": [{"date": None, "description": "Northside Market", "amount": "29.43"}]}
                     if isinstance(m[0]["content"], list) else {"items": [{"i": 0, "category": "groceries", "confidence": 0.8}]})
    out = importer.parse_upload(make(":memory:"), "r.png", png, llm, TODAY)
    r = out["rows"][0]
    assert (r["date"], r["amount"], r["category"]) == ("2026-11-14", 29.43, "Groceries")
    assert any("no readable date" in n for n in out["notes"])


def test_rejects_unknown_and_empty_files():
    for name, data in (("x.exe", b"MZ..."), ("x.csv", b"")):
        try:
            importer.parse_upload(make(":memory:"), name, data, fake_llm({}), TODAY)
            assert False
        except calc.FinanceError:
            pass


def _workbook(sheets):
    import io
    from openpyxl import Workbook
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets:
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_xlsx_with_title_rows_real_dates_and_numbers():
    from datetime import datetime
    data = _workbook([
        ("Checking", [["Example Bank"], [], ["Date", "Description", "Amount"],
                      [datetime(2026, 10, 3), "COSTCO WHSE #123", -180.0],
                      [datetime(2026, 10, 4), "SHELL OIL 5512", -45.1],
                      [datetime(2026, 10, 5), "PAYMENT THANK YOU", 500.0], [], ["Total", "", ""]]),
        ("Notes", [["ignored"]])])
    out = importer.parse_upload(make(":memory:"), "stmt.xlsx", data, fake_llm(MAP), TODAY)
    assert out["kind"] == "xlsx"
    rows = {r["description"]: r for r in out["rows"]}
    assert rows["COSTCO WHSE #123"]["date"] == "2026-10-03" and rows["COSTCO WHSE #123"]["amount"] == 180.0
    assert rows["COSTCO WHSE #123"]["category"] == "Groceries" and rows["SHELL OIL 5512"]["amount"] == 45.1
    assert rows["PAYMENT THANK YOU"]["skipped"] and len(out["rows"]) == 3


def test_xlsx_uses_the_first_sheet_that_has_transactions():
    data = _workbook([("Summary", [["Account", "Balance"], ["Checking", 5000]]),
                      ("Activity", [["Date", "Payee", "Debit", "Credit"], ["2026-10-03", "Costco", 180.0, None]])])
    out = importer.parse_upload(make(":memory:"), "a.xlsx", data, fake_llm(MAP), TODAY)
    assert [(r["description"], r["amount"]) for r in out["rows"]] == [("Costco", 180.0)]
    assert any('"Activity"' in n for n in out["notes"])


def test_xlsx_errors_are_friendly():
    import zipfile, io
    buf = io.BytesIO()
    zipfile.ZipFile(buf, "w").writestr("hello.txt", "not a workbook")
    for name, data in (("fake.xlsx", buf.getvalue()), ("old.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 20),
                       ("macro.xlsm", b"PK\x03\x04" + b"0" * 20)):
        try:
            importer.parse_upload(make(":memory:"), name, data, fake_llm({}), TODAY)
            assert False, name
        except calc.FinanceError as e:
            assert "xlsx" in str(e).lower() or ".xlsx" in str(e)
    empty = _workbook([("Sheet", [["nothing", "here"]])])
    try:
        importer.parse_upload(make(":memory:"), "e.xlsx", empty, fake_llm({}), TODAY)
        assert False
    except calc.FinanceError:
        pass


def test_csv_header_can_sit_below_a_title():
    csv_text = "Example Bank\nAccount 1234\nDate,Description,Amount\n10/03/2026,COSTCO,-10.00\n"
    out = importer.parse_upload(make(":memory:"), "t.csv", csv_text.encode(), fake_llm(MAP), TODAY)
    assert [(r["date"], r["amount"]) for r in out["rows"]] == [("2026-10-03", 10.0)]


def test_extract_json_handles_fences_and_prose():
    assert importer.extract_json('Sure!\n```json\n{"items": [1]}\n```') == {"items": [1]}


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)} passed")
