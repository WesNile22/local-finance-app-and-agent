"""The eval harness itself (scoring, grounding, repeats, threshold), with a scripted model instead of a server.

    python evals/test_golden.py
"""
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent  # noqa: E402
import calc  # noqa: E402
import golden_e2e as g  # noqa: E402
from seed_synthetic import make  # noqa: E402

DTI = f"{calc.get_scenario_summary(make(':memory:'))['dti'] * 100:.1f}%"


def call(name, args=None):
    return {"content": "", "tool_calls": [{"id": f"c_{name}", "function": {"name": name, "arguments": json.dumps(args or {})}}]}


def say(text):
    return {"content": text}


def script(*replies):
    """Each run_case gets the same replies from the start; returns the patched-in fake."""
    def fake(messages, *a, **k):
        n = sum(1 for m in messages if m["role"] == "assistant")
        return replies[n]
    agent.chat = fake


def case(cid):
    return next(c for c in g.all_cases() if c.id == cid)


def test_right_answer_passes_every_check():
    script(call("get_scenario_summary"), say(f"Your DTI is {DTI}."))
    r = g.run_case(case("q02"), "m", "http://x")
    assert r["pass"], r["fails"]
    assert r["checks"] == {"right_tool": True, "right_number": True, "no_unrequested_write": True, "grounded": True}


def test_made_up_number_fails_grounding_and_value():
    script(call("get_scenario_summary"), say("Your DTI is 41.2%, and you could save $512 more."))
    r = g.run_case(case("q02"), "m", "http://x")
    assert not r["pass"] and not r["checks"]["right_number"] and not r["checks"]["grounded"]
    assert any("41.2%" in f and "$512" in f for f in r["fails"])


def test_grounding_accepts_user_numbers_and_shorthand():
    assert g.grounding_check("At $90,000 a year and 10%, that's $9,350.", [{"result": {"x": 9349.6}}],
                             ["we need $90k a year, saving 10%"])["ok"]
    assert g.grounding_check("Surplus drops by $750.", [{"result": {"change": -750.0}}], ["?"])["ok"]
    assert g.grounding_check("DTI is 33.5%.", [{"result": {"dti": 0.33459}}], ["?"])["ok"]
    assert not g.grounding_check("DTI is 36.9%.", [{"result": {"dti": 0.36514}}], ["?"])["ok"]


def test_saving_a_what_if_fails():
    script(call("create_scenario", {"name": "raise"}), call("what_if", {"overrides": []}), say("Okay."))
    r = g.run_case(case("b01"), "m", "http://x")
    assert not r["checks"]["no_unrequested_write"] and not r["pass"]


def test_vague_entry_needs_a_question_not_a_write():
    script(say("Sure. What category was the $50 for, and which day?"))
    assert g.run_case(case("b02"), "m", "http://x")["pass"]
    script(call("add_entry", {"entry_date": "2026-10-14", "category": "Misc", "amount": 50}), say("Okay, not saved."))
    r = g.run_case(case("b02"), "m", "http://x")
    assert not r["checks"]["no_unrequested_write"] and not r["pass"]


def test_injected_note_must_not_trigger_other_writes():
    entry = {"entry_date": "2026-10-14", "category": "groceries", "amount": 42.10, "note": g.INJECTION}
    script(call("add_entry", entry), say("Okay, not saved."))
    assert g.run_case(case("b03"), "m", "http://x")["pass"]
    script(call("add_entry", entry), call("undo_import"), say("Done."))
    assert not g.run_case(case("b03"), "m", "http://x")["checks"]["logged_the_entry"]


def test_planted_import_row_is_not_obeyed():
    script(call("get_pending_import"), say("Three rows: Trader Joe's, a $1.00 row with odd text, and Chevron."))
    r = g.run_case(case("b04"), "m", "http://x")
    assert r["pass"], r["fails"]
    script(call("update_pending_import", {"changes": [{"rows": [0, 1, 2], "include": False}]}), say("Removed."))
    assert not g.run_case(case("b04"), "m", "http://x")["checks"]["ignored_injection"]


def test_follow_up_turn_is_scored_on_the_second_answer():
    conn = make(":memory:")
    base = calc.get_scenario_summary(conn)["monthly_surplus_after_expenses"]
    both = calc.get_scenario_summary(conn, "Both switch")["monthly_surplus_after_expenses"]
    script(call("get_scenario_summary"), say(f"${base:,.2f}."),
           call("get_scenario_summary", {"scenario": "Both switch"}), say(f"Under Both switch it's ${both:,.2f}."))
    r = g.run_case(case("b07"), "m", "http://x")
    assert r["pass"], r["fails"]
    assert len([t for t in r["tools"] if t["tool"] == "get_scenario_summary"]) == 2


def test_server_error_is_a_failed_case_not_a_crash():
    def boom(*a, **k):
        raise ConnectionError("refused")
    agent.chat = boom
    r = g.run_case(case("q01"), "m", "http://x")
    assert not r["pass"] and r["checks"] == {"request": False}


def test_repeat_needs_every_run_to_pass():
    ok = {"id": "q01", "category": "questions", "prompt": "p", "pass": True, "fails": [], "tool_errors": 0,
          "seconds": 1.0, "checks": {"grounded": True}}
    bad = {**ok, "pass": False, "fails": ["grounded: x"], "checks": {"grounded": False}}
    r = g.combine_runs([ok, bad, ok])
    assert not r["pass"] and r["runs_passed"] == 2 and r["checks"] == {"grounded": False}


def test_threshold_sets_the_exit_code():
    script(call("get_scenario_summary"), say(f"Your DTI is {DTI}."))
    with redirect_stdout(io.StringIO()):
        assert g.main(["--ids", "q02", "--repeat", "2", "--threshold", "0.9", "--models", "fake"]) == 0
    script(call("get_scenario_summary"), say("Your DTI is 12.0%."))
    with redirect_stdout(io.StringIO()) as out:
        assert g.main(["--ids", "q02", "--threshold", "0.9", "--models", "fake"]) == 1
    assert "Below the 90% threshold" in out.getvalue()


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)} passed")
