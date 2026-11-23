"""Chat sessions for the web UI.

Same tool loop as agent.py, but a write (add_entry, create_scenario) pauses the turn and waits for the
user to approve it in the browser. The model only ever talks to the local server in agent.BASE_URL (see llm_config.py).
"""
from __future__ import annotations

import json
import threading
import uuid

import agent
import calc
from tracing import traceable
from tools import WRITE_TOOLS, describe_write, dispatch

MAX_STEPS = 8
MAX_SESSIONS = 20
LOCAL_HOSTS = agent.LOCAL_HOSTS


def assert_local_model() -> None:
    agent.assert_local_model()


class Session:
    def __init__(self):
        self.messages = [agent.system_message()]
        self.queue: list[dict] = []
        self.pending: dict | None = None
        self.trace: list[dict] = []
        self.steps = 0
        self.lock = threading.Lock()

    def _record(self, call, name, args, result):
        self.trace.append({"tool": name, "args": args, "result": result})
        for_model = {k: v for k, v in result.items() if k != "yearly"} if isinstance(result, dict) else result
        self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(for_model)})

    def _drain(self, conn):
        while self.queue:
            call = self.queue.pop(0)
            name = call["function"]["name"]
            raw = call["function"].get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else raw
            except json.JSONDecodeError:
                self._record(call, name, None, {"error": f"arguments were not valid JSON: {str(raw)[:200]}"})
                continue
            if name in WRITE_TOOLS:
                self.pending = {"call": call, "name": name, "args": args, "description": describe_write(name, args)}
                return
            self._record(call, name, args, dispatch(conn, name, args))

    def _loop(self, conn) -> str | None:
        while self.steps < MAX_STEPS:
            self._drain(conn)
            if self.pending:
                return None
            self.steps += 1
            msg = agent.normalize_message(agent.chat(self.messages))
            calls = msg.get("tool_calls") or []
            self.messages.append(msg)
            if not calls:
                return msg["content"]
            self.queue = list(calls)
        return "(stopped: too many tool steps)"

    def _payload(self, answer):
        charts = [t["result"] for t in self.trace
                  if t["tool"] == "run_monte_carlo" and isinstance(t["result"], dict) and "yearly" in t["result"]]
        tools = [{"tool": t["tool"], "args": t["args"],
                  "error": t["result"].get("error") if isinstance(t["result"], dict) else None} for t in self.trace]
        pending = None
        if self.pending:
            pending = {"name": self.pending["name"], "description": self.pending["description"]}
        ok = lambda t: isinstance(t["result"], dict) and "error" not in t["result"]
        exports = [t["result"] for t in self.trace if t["tool"] == "prepare_export" and ok(t)]
        undone = [t["result"] for t in self.trace if t["tool"] == "undo_import" and ok(t) and t["result"].get("status") == "undone"]
        import_updated = any(t["tool"] == "update_pending_import" and ok(t) for t in self.trace)
        return {"answer": answer, "pending": pending, "tools": tools, "charts": charts, "exports": exports,
                "undone": undone, "import_updated": import_updated}

    @traceable(run_type="chain", name="chat_send",
               process_inputs=lambda i: {"text": i.get("text"), "context": i.get("context")})
    def send(self, conn, text: str, context: str | None = None) -> dict:
        if self.pending:
            raise calc.FinanceError("Approve or cancel the pending change first")
        self.trace, self.steps = [], 0
        context = " ".join("".join(c if c.isprintable() else " " for c in (context or "")).split())[:300]
        content = f"(App context, not typed by the user: {context})\n{text}" if context else text
        self.messages.append({"role": "user", "content": content})
        return self._payload(self._loop(conn))

    @traceable(run_type="chain", name="chat_confirm", process_inputs=lambda i: {"approve": i.get("approve")})
    def resolve(self, conn, approve: bool) -> dict:
        if not self.pending:
            raise calc.FinanceError("Nothing is waiting for approval")
        p, self.pending = self.pending, None
        self.trace, self.steps = [], 0
        if approve:
            self._record(p["call"], p["name"], p["args"], dispatch(conn, p["name"], p["args"]))
        else:
            self._record(p["call"], p["name"], p["args"],
                         {"status": "cancelled", "message": "The user declined. Nothing was saved."})
        return self._payload(self._loop(conn))


_sessions: dict[str, Session] = {}
_guard = threading.Lock()


def get_session(session_id: str | None) -> tuple[str, Session]:
    with _guard:
        if session_id and session_id in _sessions:
            return session_id, _sessions[session_id]
        if len(_sessions) >= MAX_SESSIONS:
            _sessions.pop(next(iter(_sessions)))
        sid = uuid.uuid4().hex
        _sessions[sid] = Session()
        return sid, _sessions[sid]


def drop_session(session_id: str) -> None:
    with _guard:
        _sessions.pop(session_id, None)


def model_status() -> dict:
    import urllib.request
    import tracing
    info = {"provider": agent.PROVIDER, "model": agent.MODEL, "base_url": agent.BASE_URL, "reachable": False, "loaded": False,
            "tracing": tracing.status()}
    try:
        with urllib.request.urlopen(f"{agent.BASE_URL}/models", timeout=2) as r:
            ids = [m["id"] for m in json.load(r).get("data", [])]
        info.update(reachable=True, loaded=agent.MODEL in ids)
    except Exception:
        pass
    return info
