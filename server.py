"""Local web app: serves the UI and a small JSON API over calc.py.

    python server.py                  # http://127.0.0.1:8000
    FINANCE_HOME=/some/folder python server.py     # where your real data lives
    FINANCE_DEMO=1 python server.py                # demo data only, never opens your real database

Binds to localhost only. Nothing leaves this machine, unless you turn on LangSmith tracing for demo data
(see tracing.py).
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from urllib.error import HTTPError, URLError

import uvicorn
from fastapi import Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

import agent
import calc
import chat
import exporter
import importer
import paths
import tracing
import tools

ROOT = Path(__file__).resolve().parent
REAL_DB = paths.REAL_DB
DEMO_DB = ROOT / "data" / "demo.db"
ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")


def resolve_db() -> tuple[Path, bool]:
    """Your own database if it exists, otherwise a demo copy of the fake household."""
    demo_only = os.environ.get("FINANCE_DEMO") == "1"
    env = None if demo_only else os.environ.get("FINANCE_DB")
    if env:
        p = Path(env)
        return p, p.name.startswith(("demo", "synthetic"))
    if REAL_DB.exists() and not demo_only:
        return REAL_DB, False
    if not DEMO_DB.exists():
        from seed_synthetic import make
        DEMO_DB.parent.mkdir(parents=True, exist_ok=True)
        make(str(DEMO_DB)).close()
    return DEMO_DB, True


DB_PATH, IS_DEMO = resolve_db()
tracing.configure(real_data=not IS_DEMO)


def _real_data_may_be_present() -> None:
    """Once someone imports a file, restores a backup or starts their own database, treat the data as real:
    tracing turns off for the rest of this run unless LANGSMITH_ALLOW_REAL_DATA=1."""
    tracing.configure(real_data=True)

app = FastAPI(title="Household Finance", docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)


SECURITY_HEADERS = {
    # The UI is plain files from this server: no inline scripts, no CDNs, no frames.
    # connect-src allows data: only because the vendored Web Awesome components fetch their built-in icons from
    # inline data: URLs; data: never reaches the network.
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data: blob:; connect-src 'self' data:; object-src 'none'; "
                               "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


def _cross_site(request: Request) -> bool:
    """True when another website's page sent this request. Browsers set Sec-Fetch-Site and Origin; scripts
    and tests that set neither are treated as local. The Host header is already checked by TrustedHostMiddleware."""
    site = request.headers.get("sec-fetch-site")
    if site and site not in ("same-origin", "none"):
        return True
    origin = request.headers.get("origin")
    if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
        host = request.headers.get("host", "")
        return origin not in (f"http://{host}", f"https://{host}")
    return False


@app.middleware("http")
async def guard_and_headers(request: Request, call_next):
    if request.url.path.startswith("/api") and _cross_site(request):
        # Blocks other web pages from reading, changing or exporting your data through this unauthenticated API.
        resp = JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
    else:
        resp = await call_next(request)
        if not request.url.path.startswith("/api"):
            resp.headers["Cache-Control"] = "no-cache"
    for k, v in SECURITY_HEADERS.items():
        resp.headers.setdefault(k, v)
    return resp


@app.exception_handler(calc.FinanceError)
async def finance_error(_: Request, exc: calc.FinanceError):
    return JSONResponse({"detail": str(exc)}, status_code=400)


def get_conn():
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.execute("PRAGMA foreign_keys = ON")
    calc.ensure_schema(conn)
    try:
        yield conn
    finally:
        conn.close()


class Override(BaseModel):
    target: str
    target_name: str
    op: str
    value: float | None = None


class WhatIf(BaseModel):
    overrides: list[Override]
    base_scenario: str | None = None


class NewScenario(BaseModel):
    name: str
    description: str = ""
    overrides: list[Override]


class Entry(BaseModel):
    entry_date: str
    category: str
    amount: float
    precision: str = "exact"
    note: str | None = None


class MonteCarlo(BaseModel):
    years_to_retirement: int
    retirement_years: int
    annual_spending: float
    scenario: str | None = None
    expected_real_return: float = 0.05
    volatility: float = 0.15
    extra_monthly_contribution: float = 0.0


class Setup(BaseModel):
    categories: list[dict]
    earners: list[dict]


class ChatMessage(BaseModel):
    session_id: str | None = None
    message: str
    context: str | None = None


class ChatConfirm(BaseModel):
    session_id: str
    approve: bool


class ImportEdit(BaseModel):
    rows: list[dict] = []          # [{id, category?, include?, date?, amount?}]
    remember: bool | None = None


class UndoImport(BaseModel):
    batch_id: int | None = None


class Account(BaseModel):
    name: str
    account_type: str
    balance: float
    as_of: str


def _ov(items):
    return [o.model_dump() for o in items]


@app.get("/api/meta")
def meta(conn=Depends(get_conn)):
    return {"demo": IS_DEMO, "db": DB_PATH.name, "llm": agent.CONFIG.as_dict(), **calc.list_categories(conn)}


@app.get("/api/summary")
def summary(scenario: str | None = None, conn=Depends(get_conn)):
    return calc.get_scenario_summary(conn, scenario)


@app.get("/api/scenarios")
def scenarios(conn=Depends(get_conn)):
    return calc.list_scenarios(conn)


@app.get("/api/scenario-summaries")
def scenario_summaries(conn=Depends(get_conn)):
    names = [s["name"] for s in calc.list_scenarios(conn)["scenarios"]]
    return {"scenarios": [calc.get_scenario_summary(conn, n) for n in names]}


@app.post("/api/what-if")
def what_if(body: WhatIf, conn=Depends(get_conn)):
    return calc.what_if(conn, _ov(body.overrides), body.base_scenario)


@app.post("/api/scenarios")
def create_scenario(body: NewScenario, conn=Depends(get_conn)):
    return calc.create_scenario(conn, body.name, body.description, _ov(body.overrides))


@app.delete("/api/scenarios")
def delete_scenario(name: str, conn=Depends(get_conn)):
    return calc.delete_scenario(conn, name)


@app.get("/api/entries")
def entries(start: str, end: str, category: str | None = None, conn=Depends(get_conn)):
    return calc.list_entries(conn, start, end, category)


@app.post("/api/entries")
def add_entry(body: Entry, conn=Depends(get_conn)):
    return calc.add_entry(conn, body.entry_date, body.category, body.amount, body.precision, body.note)


@app.put("/api/entries/{entry_id}")
def update_entry(entry_id: int, body: Entry, conn=Depends(get_conn)):
    return calc.update_entry(conn, entry_id, body.entry_date, body.category, body.amount, body.precision, body.note)


@app.delete("/api/entries/{entry_id}")
def delete_entry(entry_id: int, conn=Depends(get_conn)):
    return calc.delete_entry(conn, entry_id)


@app.get("/api/budget")
def budget(month: str, scenario: str | None = None, conn=Depends(get_conn)):
    return calc.budget_vs_actual(conn, month, scenario)


@app.post("/api/monte-carlo")
def monte_carlo(body: MonteCarlo, conn=Depends(get_conn)):
    return calc.monte_carlo(conn, **body.model_dump())


@app.get("/api/setup")
def get_setup(conn=Depends(get_conn)):
    return calc.get_setup(conn)


@app.put("/api/setup")
def save_setup(body: Setup, conn=Depends(get_conn)):
    return calc.save_setup(conn, body.categories, body.earners)


@app.post("/api/accounts")
def add_account(body: Account, conn=Depends(get_conn)):
    return calc.save_account(conn, body.name, body.account_type, body.balance, body.as_of)


@app.put("/api/accounts/{account_id}")
def update_account(account_id: int, body: Account, conn=Depends(get_conn)):
    return calc.save_account(conn, body.name, body.account_type, body.balance, body.as_of, account_id)


@app.delete("/api/accounts/{account_id}")
def delete_account(account_id: int, conn=Depends(get_conn)):
    return calc.delete_account(conn, account_id)


def _llm_call(fn):
    chat.assert_local_model()
    try:
        return fn()
    except HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        return JSONResponse({"detail": f"The local model server refused the request: {msg or e}. "
                                       "If it says it failed to load, unload other models in LM Studio to free memory."},
                            status_code=502)
    except (URLError, TimeoutError, ConnectionError, OSError) as e:
        return JSONResponse({"detail": f"Can't reach the local model at {agent.BASE_URL} ({e}). "
                                       "Start LM Studio's server and load the model."}, status_code=502)


@app.get("/api/chat/status")
def chat_status():
    return chat.model_status()


@app.post("/api/chat")
def chat_send(body: ChatMessage, conn=Depends(get_conn)):
    sid, session = chat.get_session(body.session_id)
    with session.lock:
        out = _llm_call(lambda: session.send(conn, body.message.strip(), body.context))
    return out if isinstance(out, JSONResponse) else {"session_id": sid, **out}


@app.post("/api/chat/confirm")
def chat_confirm(body: ChatConfirm, conn=Depends(get_conn)):
    sid, session = chat.get_session(body.session_id)
    with session.lock:
        out = _llm_call(lambda: session.resolve(conn, body.approve))
    return out if isinstance(out, JSONResponse) else {"session_id": sid, **out}


@app.delete("/api/chat/{session_id}")
def chat_reset(session_id: str):
    chat.drop_session(session_id)
    return {"status": "cleared"}


@app.post("/api/import/parse")
async def import_parse(request: Request, filename: str = "", conn=Depends(get_conn)):
    try:
        length = int(request.headers.get("content-length") or 0)
    except ValueError:
        raise calc.FinanceError("Bad Content-Length")
    if length > importer.MAX_BYTES:
        raise calc.FinanceError("That file is over 10 MB")
    chunks, size = [], 0
    async for chunk in request.stream():  # enforce the cap while reading, not just from the header
        size += len(chunk)
        if size > importer.MAX_BYTES:
            raise calc.FinanceError("That file is over 10 MB")
        chunks.append(chunk)
    data = b"".join(chunks)
    _real_data_may_be_present()
    if filename.lower().endswith(".json") or data.lstrip()[:1] == b"{":
        return await run_in_threadpool(lambda: exporter.restore_preview(conn, data, filename))
    return await run_in_threadpool(lambda: _llm_call(
        lambda: importer.store_pending(importer.parse_upload(conn, filename, data), filename)))


@app.get("/api/import/{pid}")
def import_get(pid: str):
    return importer.get_pending(pid)


@app.patch("/api/import/{pid}")
def import_edit(pid: str, body: ImportEdit, conn=Depends(get_conn)):
    changes = []
    for r in body.rows:
        if "id" not in r:
            raise calc.FinanceError("Each edited row needs its id")
        changes.append({"rows": [r["id"]], **{k: r[k] for k in ("category", "include", "date", "amount") if k in r}})
    return importer.update_pending(conn, pid, changes, body.remember)


@app.post("/api/import/{pid}/commit")
def import_commit(pid: str, conn=Depends(get_conn)):
    return importer.commit_pending(conn, pid)


@app.delete("/api/import/{pid}")
def import_discard(pid: str):
    return importer.discard_pending(pid)


@app.post("/api/imports/undo")
def import_undo(body: UndoImport, conn=Depends(get_conn)):
    return calc.undo_import(conn, body.batch_id)


@app.get("/api/export/{kind}/preview")
def export_preview(kind: str, month: str | None = None, year: int | None = None, format: str | None = None, conn=Depends(get_conn)):
    return tools.export_preview(conn, kind, month, year, format)


@app.get("/api/export/{kind}")
def export_file(kind: str, month: str | None = None, year: int | None = None, format: str | None = None, conn=Depends(get_conn)):
    spec = exporter.build(conn, kind, month, year, format)
    return Response(exporter.render(spec), media_type=exporter.MIME[spec["format"]],
                    headers={"Content-Disposition": f'attachment; filename="{spec["filename"]}"', "Cache-Control": "no-store"})


@app.post("/api/restore/{rid}")
def restore(rid: str, conn=Depends(get_conn)):
    return exporter.restore(conn, rid, DB_PATH.parent / "backups")


@app.post("/api/start-fresh")
def start_fresh():
    """Create finance.db in your data folder (paths.py) with the demo's categories but every amount at zero."""
    global DB_PATH, IS_DEMO
    if os.environ.get("FINANCE_DEMO") == "1":
        raise calc.FinanceError("Demo-only mode is on")
    if REAL_DB.exists():
        raise calc.FinanceError("Your database already exists")
    paths.ensure_home()
    from db import build
    from seed_synthetic import HOUSEHOLD
    data = json.loads(HOUSEHOLD.read_text())
    for c in data["categories"]:
        c["monthly"] = 0
        c.pop("payoff_month", None)
    for e in data["earners"]:
        e.update(gross_monthly=0, net_monthly=None, retirement_contrib_monthly=0)
    data["accounts"], data["scenarios"] = [], []
    build(REAL_DB, data).close()
    DB_PATH, IS_DEMO = REAL_DB, False
    _real_data_may_be_present()
    return {"status": "created"}


@app.post("/api/reset-demo")
def reset_demo():
    """Rebuild the demo database. Refuses to touch anything that isn't the demo."""
    if not IS_DEMO or DB_PATH != DEMO_DB:
        raise calc.FinanceError("Reset only applies to the built-in demo data")
    DEMO_DB.unlink(missing_ok=True)
    from seed_synthetic import make
    make(str(DEMO_DB)).close()
    return {"status": "reset"}


app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    host = os.environ.get("HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost", "::1") and os.environ.get("ALLOW_LAN") != "1":
        raise SystemExit(f"Refusing to listen on {host}: the app has no login, so anyone on your network could read your "
                         "finances. Put authentication and HTTPS in front of it first, then set ALLOW_LAN=1.")
    print(f"Using {DB_PATH}{'  (DEMO DATA)' if IS_DEMO else ''}\nYour data folder: {paths.home_dir()}\n"
          f"Chat model: {agent.CONFIG.describe()}\nOpen http://{host}:{port}")
    uvicorn.run(app, host=host, port=port, log_level="warning")
