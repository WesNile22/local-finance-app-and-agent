"""Optional LangSmith tracing for the chat agent.

Off unless all of these hold:
  - the langsmith package is installed and LANGSMITH_API_KEY is set (in the environment or .env),
  - LANGSMITH_TRACING=true,
  - the app is running on demo/synthetic data, OR you set LANGSMITH_ALLOW_REAL_DATA=1.

Traces contain every chat message and tool result, and they go to LangSmith's servers. The real
database stays untraced by default, so the "nothing leaves the Mac" promise holds unless you opt in.

Call configure(real_data=...) once you know which database is in use. Until then tracing is off.
"""
from __future__ import annotations

import functools
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
except ImportError:  # python-dotenv is optional; plain environment variables still work
    pass

try:
    from langsmith import traceable
    from langsmith import run_trees as _run_trees
except ImportError:
    _run_trees = None

    def traceable(*dargs, **dkwargs):
        def deco(fn):
            @functools.wraps(fn)
            def wrapper(*a, langsmith_extra=None, **k):
                return fn(*a, **k)
            return wrapper
        if len(dargs) == 1 and callable(dargs[0]) and not dkwargs:
            return deco(dargs[0])
        return deco

_state = {"enabled": False, "reason": "not configured"}


def _set(enabled: bool, reason: str) -> bool:
    _state.update(enabled=enabled, reason=reason)
    if _run_trees is not None:
        _run_trees.configure(enabled=enabled)
    return enabled


_set(False, "not configured")  # safe default until configure() runs


def configure(real_data: bool) -> bool:
    """Turn tracing on or off for this process. Returns whether it ended up on."""
    if _run_trees is None:
        return _set(False, "langsmith package not installed")
    if os.environ.get("LANGSMITH_TRACING", "").lower() != "true":
        return _set(False, "LANGSMITH_TRACING is not true")
    if not os.environ.get("LANGSMITH_API_KEY"):
        return _set(False, "LANGSMITH_API_KEY is empty")
    if real_data and os.environ.get("LANGSMITH_ALLOW_REAL_DATA") != "1":
        return _set(False, "real data (set LANGSMITH_ALLOW_REAL_DATA=1 to trace it)")
    project = os.environ.get("LANGSMITH_PROJECT", "household-finance")
    return _set(True, f"project {project}, {'REAL' if real_data else 'demo'} data")


def disable(reason: str = "turned off for this run") -> bool:
    """Turn tracing off for the rest of this process, whatever .env says."""
    return _set(False, reason)


def status() -> dict:
    return dict(_state)
