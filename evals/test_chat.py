"""Chat session logic with a scripted fake model: approval flow, cancel, and chart payloads.

    python evals/test_chat.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent  # noqa: E402
import calc  # noqa: E402
import chat  # noqa: E402
from seed_synthetic import make  # noqa: E402


def call(name, args, cid="c1"):
    return {"id": cid, "function": {"name": name, "arguments": json.dumps(args)}}


def script(*replies):
    it = iter(replies)
    agent.chat = lambda messages, *a, **k: next(it)


def test_read_tool_then_answer():
    conn = make(":memory:")
    script({"content": "", "tool_calls": [call("get_scenario_summary", {})]}, {"content": "Your DTI is 33.5%."})
    out = chat.Session().send(conn, "What's our DTI?")
    assert out["answer"] == "Your DTI is 33.5%." and out["pending"] is None
    assert [t["tool"] for t in out["tools"]] == ["get_scenario_summary"]


def test_write_waits_for_approval_then_saves():
    conn = make(":memory:")
    before = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    s = chat.Session()
    script({"content": "", "tool_calls": [call("add_entry", {"entry_date": "2026-10-13", "category": "groceries",
                                                             "amount": 180, "precision": "rough"})]},
           {"content": "Logged."})
    out = s.send(conn, "about $180 groceries yesterday")
    assert out["pending"] and "180" in out["pending"]["description"]
    assert conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == before
    try:
        s.send(conn, "another message")
        assert False
    except calc.FinanceError:
        pass
    done = s.resolve(conn, True)
    assert done["answer"] == "Logged." and done["pending"] is None
    assert conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == before + 1


def test_cancel_saves_nothing():
    conn = make(":memory:")
    before = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    s = chat.Session()
    script({"content": "", "tool_calls": [call("add_entry", {"entry_date": "2026-10-13", "category": "Fuel",
                                                             "amount": 40, "precision": "exact"})]},
           {"content": "Okay, not saved."})
    s.send(conn, "log $40 gas")
    out = s.resolve(conn, False)
    assert out["answer"] == "Okay, not saved."
    assert conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == before


def test_monte_carlo_returns_chart_but_hides_series_from_model():
    conn = make(":memory:")
    s = chat.Session()
    args = {"years_to_retirement": 20, "retirement_years": 30, "annual_spending": 90000}
    script({"content": "", "tool_calls": [call("run_monte_carlo", args)]}, {"content": "About 28%."})
    out = s.send(conn, "odds?")
    assert len(out["charts"]) == 1 and len(out["charts"][0]["yearly"]) == 51
    tool_msg = [m for m in s.messages if m["role"] == "tool"][0]
    assert "yearly" not in json.loads(tool_msg["content"])


def test_app_context_reaches_the_model_but_is_cleaned():
    conn = make(":memory:")
    s = chat.Session()
    script({"content": "Okay."})
    s.send(conn, "run this at 4%", context="viewing Retirement;\nlast simulation: 20 years\x00" + "x" * 400)
    sent = [m for m in s.messages if m["role"] == "user"][0]["content"]
    assert sent.startswith("(App context, not typed by the user: viewing Retirement; last simulation") and "\n" not in sent.split("\n")[0][:60]
    assert sent.endswith("\nrun this at 4%") and len(sent.split("\n")[0]) < 400 and "\x00" not in sent
    s2 = chat.Session()
    script({"content": "Hi."})
    s2.send(conn, "hello")
    assert [m for m in s2.messages if m["role"] == "user"][0]["content"] == "hello"


def test_remote_model_url_is_refused():
    old = agent.BASE_URL
    agent.BASE_URL = "https://api.example.com/v1"
    try:
        chat.assert_local_model()
        assert False
    except calc.FinanceError:
        pass
    finally:
        agent.BASE_URL = old


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)} passed")
