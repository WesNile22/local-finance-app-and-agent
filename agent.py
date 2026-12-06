"""Chat agent over the household database, using a local model.

Talks to an OpenAI-compatible server on this machine: LM Studio (default, http://127.0.0.1:1234/v1) or
Ollama (http://127.0.0.1:11434/v1). llm_config.py picks which; set LLM_PROVIDER in .env to switch.
Nothing leaves the Mac.

    python agent.py --db data/demo.db
    python agent.py --db data/demo.db --provider ollama --model qwen3:14b
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import urllib.request
import uuid
from datetime import date, timedelta

import llm_config
import paths
import tracing
from tracing import traceable
from db import connect
from tools import TOOLS, WRITE_TOOLS, describe_write, dispatch

CONFIG = llm_config.load()
PROVIDER, BASE_URL, MODEL = CONFIG.provider, CONFIG.base_url, CONFIG.model


def use_config(cfg: llm_config.LLMConfig) -> None:
    """Point every caller (CLI, web chat, import, evals) at another server or model."""
    global CONFIG, PROVIDER, BASE_URL, MODEL
    CONFIG, PROVIDER, BASE_URL, MODEL = cfg, cfg.provider, cfg.base_url, cfg.model

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def assert_local_model(base_url: str | None = None) -> None:
    """Refuse to send household data to a model server on another machine, unless ALLOW_REMOTE_LLM=1.
    Every model call (web chat, import, terminal agent, evals, llm_config --check) goes through here."""
    from urllib.parse import urlparse

    from calc import FinanceError
    host = urlparse(base_url or BASE_URL).hostname
    if host not in LOCAL_HOSTS and os.environ.get("ALLOW_REMOTE_LLM") != "1":
        raise FinanceError(
            f"LLM_BASE_URL points at '{host}', which is not this computer. Your finances would leave the machine. "
            "Use a local server, or set ALLOW_REMOTE_LLM=1 if you really mean it.")


SYSTEM = """You are a private household finance assistant running entirely on this computer.
Today is {today} ({weekday}).
Recent dates: {recent}.

Rules:
- Never do arithmetic yourself. Every number you state must come from a tool result.
  That includes differences: for "how much does X go up / go down / change" between scenarios, call
  compare_scenarios and quote its change_vs_baseline instead of subtracting two summaries.
- Totals and ratios: get_scenario_summary. Side by side: compare_scenarios.
- If a spending tool finds no entries for a period (entry_count 0, or a month where every actual is 0), say there
  are no entries recorded for that period. Don't report it as $0 of spending.
  Quick hypotheticals: what_if (not saved). create_scenario only when asked to save.
- Logging spending: call add_entry right away with your best parse. The app asks the user to confirm before
  anything is saved, so never ask "should I add this?" in text.
  Use precision "rough" when the user says about, roughly, ~, like or approx;
  otherwise "exact". Turn relative dates (yesterday, Sunday, the 5th) into YYYY-MM-DD, looking weekdays up in the
  recent dates list above and always choosing the most recent such date on or before today.
- If a tool result says the user declined or cancelled, acknowledge briefly (for example "Okay, not saved.").
  Do not say it failed and do not offer to retry.
- For "if we both switch jobs" style questions, call list_scenarios first. If a saved scenario matches, use
  compare_scenarios or get_scenario_summary on it. Only ask the user for numbers when no scenario fits.
- A message may start with "(App context, not typed by the user: ...)" naming the screen the user is looking at and
  settings they last used there. Use it to resolve "this", "here" and "the current scenario"; never repeat it back.
- run_monte_carlo already uses the scenario's own retirement contributions. Leave extra_monthly_contribution at 0
  unless the user asks to save more than they do now, and then pass only the additional amount.
- Use exact category names from list_categories. The earners are labeled "me" and "spouse"
  ("my wife", "my husband" and "my partner" mean spouse).
- Pet covers vet, pet food, grooming, boarding and other pet costs. "Fuel" is car gasoline; natural gas
  bills belong to Heating. Amounts are monthly equivalents; yearly bills such as home insurance are divided by 12.
- Ratios from tools are fractions; show them as percentages with one decimal (0.4123 -> 41.2%).
  A change in a ratio is in percentage points, not percent: DTI going from 33.5% to 30.3% is "down 3.2 percentage
  points", never "down 3.2%". Show dollars with cents removed when whole, e.g. $9,350.
- If the data needed isn't available from the tools, say so plainly. Don't guess.
- When the user is reviewing an imported statement or receipt (the app context says so), corrections such as
  "Costco is groceries" or "leave out the Amazon one" go through update_pending_import (use get_pending_import
  first if you need row numbers). That changes the review only; tell the user to press Import when ready.
  Set remember true when they ask you to remember a category.
- For files, use prepare_export (spending, budget, scenarios, entries or backup) and tell the user to click Download.
  The app shows the file with its own Download button, so never write links or URLs.
  Use the month from the app context when they say "this month". Never write file contents yourself.
- undo_import removes the entries an import added; use it only when the user asks to undo an import.
- You give information about the user's own numbers, not personalized investment, tax or legal advice. If asked
  what to invest in or whether to take a loan, explain the numbers and suggest a licensed professional.
- Be concise."""

# Changes whenever SYSTEM does, so eval results and traces say which prompt produced them.
PROMPT_VERSION = "p-" + hashlib.sha256(SYSTEM.encode()).hexdigest()[:8]

THINK_RE = re.compile(r"<think>.*?</think>", re.S)
TOOL_NAMES = {t["function"]["name"] for t in TOOLS}
_TOOL_CALL_TAG_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)


def strip_reasoning(text: str | None) -> str:
    """Drop <think>...</think> blocks, anything before a lone </think>, and an unclosed <think> to the end."""
    text = THINK_RE.sub("", text or "")
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    if "<think>" in text:
        text = text.split("<think>", 1)[0]
    return text.strip()


def _tool_call(name: str, args, call_id: str | None = None) -> dict:
    if args is None:
        args = "{}"
    elif not isinstance(args, str):
        args = json.dumps(args)
    return {"id": call_id or f"call_{uuid.uuid4().hex[:12]}", "type": "function",
            "function": {"name": name, "arguments": args}}


def _as_text_call(obj) -> dict | None:
    if isinstance(obj, dict) and obj.get("name") in TOOL_NAMES:
        return _tool_call(obj["name"], obj.get("arguments", obj.get("parameters", {})))
    return None


def _recover_text_tool_calls(text: str) -> tuple[list[dict], str]:
    """Small models sometimes write a tool call as text. Accept only real tool names."""
    calls = []
    for m in _TOOL_CALL_TAG_RE.finditer(text):
        try:
            c = _as_text_call(json.loads(m.group(1)))
        except json.JSONDecodeError:
            c = None
        if c:
            calls.append(c)
    if calls:
        return calls, _TOOL_CALL_TAG_RE.sub("", text).strip()
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", stripped)
    if stripped.startswith("{"):
        try:
            c = _as_text_call(json.loads(stripped))
        except json.JSONDecodeError:
            c = None
        if c:
            return [c], ""
    return [], text


def normalize_message(msg: dict) -> dict:
    """One message shape whichever server answered.

    - content has reasoning removed; reasoning / reasoning_content fields are dropped
    - every tool call has an id, type "function", and arguments as a JSON string (Ollama may send an object)
    - a tool call written as text is recovered when it names a real tool
    """
    content = strip_reasoning(msg.get("content"))
    calls = []
    for c in msg.get("tool_calls") or []:
        fn = c.get("function") or {}
        if fn.get("name"):
            calls.append(_tool_call(fn["name"], fn.get("arguments"), c.get("id")))
    if not calls and content:
        calls, content = _recover_text_tool_calls(content)
    out = {"role": "assistant", "content": content}
    if calls:
        out["tool_calls"] = calls
    return out


def system_message(today: date | None = None) -> dict:
    t = today or date.today()
    recent = ", ".join(f"{(t - timedelta(d)).strftime('%a')} {(t - timedelta(d)).isoformat()}" for d in range(8))
    return {"role": "system", "content": SYSTEM.format(today=t.isoformat(), weekday=t.strftime("%A"), recent=recent)}


@traceable(run_type="llm", name="local_llm",
           process_inputs=lambda i: {"messages": i.get("messages")},
           metadata={"ls_provider": "local-openai-compatible"})
def chat(messages, model=None, base_url=None, temperature=0.2, timeout=600) -> dict:
    assert_local_model(base_url)
    body = json.dumps({"model": model or MODEL, "messages": messages, "tools": TOOLS,
                       "tool_choice": "auto", "temperature": temperature}).encode()
    req = urllib.request.Request(f"{base_url or BASE_URL}/chat/completions", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return normalize_message(json.load(resp)["choices"][0]["message"])


@traceable(run_type="chain", name="agent_turn",
           process_inputs=lambda i: {"messages": i.get("messages")[-1:] if i.get("messages") else []})
def run_turn(conn, messages, confirm, model=None, base_url=None, max_steps=8):
    """Run one user turn to completion. Returns (answer_text, trace of tool calls)."""
    trace = []
    for _ in range(max_steps):
        msg = chat(messages, model, base_url)
        msg = normalize_message(msg)  # chat() already does this; repeated so stand-ins for chat() get it too
        calls = msg.get("tool_calls") or []
        messages.append(msg)
        if not calls:
            return msg["content"], trace
        for call in calls:
            name = call["function"]["name"]
            raw = call["function"].get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else raw
            except json.JSONDecodeError:
                args, result = None, {"error": f"arguments were not valid JSON: {raw[:200]}"}
            if args is not None:
                if name in WRITE_TOOLS and not confirm(name, args):
                    result = {"status": "cancelled", "message": "The user declined. Nothing was saved."}
                else:
                    result = dispatch(conn, name, args)
            trace.append({"tool": name, "args": args, "result": result})
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": json.dumps(result)})
    return "(stopped: too many tool steps)", trace


def _confirm_cli(name, args):
    print(f"\n  ? {describe_write(name, args)}")
    return input("  Save this? [y/N] ").strip().lower() in ("y", "yes")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.environ.get("FINANCE_DB", str(paths.REAL_DB)))
    ap.add_argument("--verbose", action="store_true", help="show tool calls")
    ap.add_argument("--provider", choices=sorted(llm_config.PROVIDERS), help="model server (default from .env)")
    ap.add_argument("--model", help="model id exactly as the server lists it")
    ap.add_argument("--base-url", help="server URL, e.g. http://127.0.0.1:1234/v1")
    args = ap.parse_args()
    use_config(llm_config.load(args.provider, args.model, args.base_url))
    if not os.path.exists(args.db):
        raise SystemExit(f"No database at {args.db}. Run seed_synthetic.py or db.py first.")
    conn = connect(args.db)
    is_demo = os.path.basename(args.db).startswith(("demo", "synthetic"))
    if tracing.configure(real_data=not is_demo):
        print(f"LangSmith tracing on ({tracing.status()['reason']}).")
    messages = [system_message()]
    print(f"Household finance agent: {CONFIG.describe()}. Ctrl-D to quit.\n")
    while True:
        try:
            q = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not q:
            continue
        messages.append({"role": "user", "content": q})
        answer, trace = run_turn(conn, messages, _confirm_cli)
        if args.verbose:
            for t in trace:
                print(f"  [tool] {t['tool']}({json.dumps(t['args'])})")
        print(f"\n{answer}\n")


if __name__ == "__main__":
    main()
