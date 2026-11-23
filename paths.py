"""Where your real data lives: outside the project folder, so a tool or assistant opened on the
code never has it in scope. Override with FINANCE_HOME.

    macOS:  ~/Library/Application Support/HouseholdFinance
    other:  ~/.local/share/HouseholdFinance
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def home_dir() -> Path:
    env = os.environ.get("FINANCE_HOME")
    if env:
        return Path(env).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "HouseholdFinance"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "HouseholdFinance"


def ensure_home() -> Path:
    d = home_dir()
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)
    return d


REAL_DB = home_dir() / "finance.db"
HOUSEHOLD_JSON = home_dir() / "my_household.json"
