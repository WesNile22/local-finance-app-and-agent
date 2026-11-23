# Household Finance

A private, local-only household finance app: monthly cash flow, debt-to-income ratios, side-by-side
what-if scenarios, spending tracking against a budget, and a Monte Carlo retirement simulation.

**Your data never leaves your computer.** There is no cloud, no account, no telemetry, and no external
requests (not even a CDN). Everything is a small Python server on `127.0.0.1` plus a SQLite file. (The one
exception is optional developer tracing, which is off unless you set it up and never sees your real data by
default; see Privacy and security.)

It ships with a fake demo household, so you can click around before entering anything real.

## Quick start

Requires Python 3.10+.

```bash
git clone <this repo> && cd household-finance
./run.sh            # first run creates a virtualenv, then opens http://127.0.0.1:8000
```

On macOS you can also double-click `Household Finance.command`.

You'll land on the demo data. Click **Start with my own data** in the banner to create an empty database
with the same categories, then fill in your numbers on the **Setup** screen.

**Where your data is stored:** outside this folder, in
`~/Library/Application Support/HouseholdFinance` on macOS (`~/.local/share/HouseholdFinance` elsewhere).
Set `FINANCE_HOME` to put it somewhere else. Only the fake demo database lives in this project's `data/` folder.

## Screens

| Screen | What it does |
|---|---|
| **Dashboard** | Income, expenses, surplus, DTI health bars with common lender reference points, and budget vs. actual for any month |
| **Spending** | Log spending (exact or "about"), browse a month, edit or delete entries |
| **Scenarios** | A wide grid of saved scenarios against Baseline (scrolls sideways, with status dots on the DTI rows) and a what-if tool in a side panel that doesn't save anything unless you ask |
| **Retirement** | Monte Carlo simulation with a fan chart of the 10th / 50th / 90th percentile balance |
| **Setup** | Your income, expense amounts and how often they're paid (which double as the budget), and investment accounts |

### Assistant

The round chat button (bottom-right, on every screen, or press `/`) opens an assistant in a side panel that
pushes the page over so you can keep your numbers in view. The arrow in its header expands it to a full page,
`Esc` shrinks and then closes it, and it remembers its size and your conversation as you move between screens.
Ask questions in plain language, log spending, or run what-ifs and retirement simulations (the fan chart appears
in the reply). It knows which screen you're on, so "run this with a 4% return" works on the Retirement screen.
Anything that writes data waits for your Save click, and a badge on the button shows when a change is waiting.
On narrow screens it becomes a bottom sheet.

**Importing** happens in the assistant: drop a statement or receipt anywhere in the app, click the paperclip, or
use **Import a file…**. The assistant shows a review card: how many rows are ready, what was skipped (payments,
refunds), and the rows that need a look (unsure category, possible duplicate). Fix them in the card or just say
so ("Costco is groceries, and remember that", "leave out the Amazon one"). Nothing is saved until you press
**Import**, and **Undo this import** removes everything one import added.

**Exporting**: ask ("export October for my accountant") or use **Export…** for this month's spending (Excel, with
totals by category and your budget), budget vs. actual, the scenario comparison, every entry (CSV), or a full
backup (JSON). Files are made on your computer and named `household-…`. To **restore** a backup, drop it into the
assistant: it shows what would change, saves a copy of your current data first, and replaces everything only when
you confirm.

## Chat and document import need a local model

Both use a model running on your own machine through an OpenAI-compatible server such as
[LM Studio](https://lmstudio.ai) (default `http://127.0.0.1:1234/v1`) or Ollama. The default model is
`google/gemma-4-26b-a4b-qat`: it scored best on this app's evals, accepts images, and fits a 24 GB Mac
(about 16 GB, so unload other models first). The app refuses any model server that isn't on your own computer.

**Switching between LM Studio and Ollama** is one line in `.env` (copy `.env.example` to start):

```bash
LLM_PROVIDER=lmstudio        # or: ollama
LLM_MODEL_LMSTUDIO=google/gemma-4-26b-a4b-qat
LLM_MODEL_OLLAMA=qwen3:14b   # the two servers name the same model differently
```

Restart the app after changing it; the startup line shows the server and model in use, and `/api/meta` reports
them too. `LLM_MODEL` and `LLM_BASE_URL` still override both providers, and command-line flags
(`--provider`, `--model`, `--base-url`) beat everything. Then check the setup:

```bash
python llm_config.py --check
```

It confirms the server is up and lists its model ids if yours isn't there, checks the context window (at least
8,192 tokens), and runs one real tool call on the fake household. **Ollama** defaults to a small context window
and can't change it per request, so start it with `OLLAMA_CONTEXT_LENGTH=16384 ollama serve`. In LM Studio, set
Context Length when you load the model.

**Importing:** try `samples/sample_statement.csv`, `samples/sample_statement.xlsx` and `samples/sample_receipt.png`.
CSV and Excel amounts and dates are parsed by code; the model only sorts merchants into categories and reads
images. Spreadsheets need a header row with columns like Date, Description and Amount (or Debit and Credit); title
rows above it are fine, and if the workbook has several sheets the first one with transactions is used. Old `.xls`
and macro `.xlsm` files aren't supported (save as `.xlsx` or CSV). Scanned PDFs aren't supported (upload a
screenshot instead), and photos should be JPG or PNG. Rows that match an existing entry
(same date and amount) start unchecked, and your category corrections are remembered per merchant.

## Ratio definitions

- **sum** = every expense category
- **sum − childcare**
- **minimum monthly debt** = every category flagged as minimum debt (mortgage, second home, loans, car)
- **debts (+daycare)** = minimum monthly debt + childcare
- **DTI** = debts (+daycare) ÷ gross monthly income
- **DTI excl. childcare** = minimum monthly debt ÷ gross (the usual lender back-end number)
- **House DTI** = housing ÷ gross (lender front-end)
- **Monthly surplus** = take-home pay − expenses, when take-home is filled in

**Reference points on the DTI bars** are general lending rules of thumb, not advice: housing is healthy up to 28%
and tight up to 31% (the 28/36 rule; FHA allows 31); total debts are healthy up to 36% and tight up to 43%, a common
mortgage ceiling. Debts + childcare uses the same bands as a rough guide only, since lenders don't count childcare.
Real limits vary by lender, loan program, credit and savings. The bands live in `DTI_GUIDES` in `web/app.js`.

Assumptions you can change in the household JSON (`min_debt` and `housing` flags):
- `second home` counts as debt but **not** toward House DTI.
- Monthly baseline amounts double as the budget.

All math lives in `calc.py`. Ratios are fractions (0.25 = 25%).

## Monte Carlo notes

Annual steps, inflation-adjusted dollars, normally distributed returns (default 5% real return, 15% volatility).
Starting balance is the sum of your non-cash investment accounts; contributions come from the earners'
retirement contributions plus anything extra you enter. Results depend heavily on those assumptions. This is
a planning aid, not financial advice.

## Your own categories

The category list (your spreadsheet columns) comes from a JSON file. To use your own names instead of the
defaults:

```bash
mkdir -p "$HOME/Library/Application Support/HouseholdFinance"      # or your $FINANCE_HOME
cp synthetic_household.json "$HOME/Library/Application Support/HouseholdFinance/my_household.json"
# edit categories, earners, accounts in that copy, then:
python db.py          # reads my_household.json from your data folder, writes finance.db there
./run.sh
```

Each category takes either `"monthly": 250` or `"amount": 2400, "frequency": "yearly"`. Frequencies are
`monthly`, `quarterly`, `semiannual` and `yearly`; yearly and twice-a-year bills such as home and car insurance
are spread across months, so every ratio, scenario and budget uses the monthly equivalent. (If your mortgage
payment already includes insurance and property tax, leave those out.) You can also change amounts and
frequencies on the Setup screen at any time.

Your real files live outside the repository, so they can't be committed by accident. `data/` and
`my_household.json` are also gitignored as a second layer.

## Project layout

| File | Role |
|---|---|
| `server.py` | FastAPI app: JSON API plus the static UI in `web/` |
| `paths.py` | Where your real data lives (outside the project folder) |
| `web/` | The UI: plain HTML, CSS and JavaScript, no build step |
| `calc.py` | All the math and database operations |
| `schema.sql`, `db.py` | SQLite schema and loader |
| `synthetic_household.json`, `seed_synthetic.py` | Fake demo household and six months of fake spending |
| `chat.py`, `importer.py` | Chat sessions with approvals, and document import (parse, classify, dedupe, the review in progress) |
| `exporter.py` | Spreadsheet and CSV exports, backups, and validated restore |
| `llm_config.py` | Which model server and model to use (LM Studio or Ollama), and `--check` |
| `tracing.py` | Optional LangSmith tracing for development (off by default) |
| `samples/` | Fake statement (CSV and Excel) and receipt image to try the import |
| `evals/test_*.py`, `Makefile` | Unit tests (the local model is replaced by a scripted fake); `make test`, `make check`, `make eval` |
| `agent.py`, `tools.py`, `evals/golden_e2e.py` | Optional terminal chat agent over a local LLM, and its evals |

## Tests

```bash
make test     # all unit tests; no model needed (CI runs the same thing)
make check    # model server up, model listed, context window, one real tool call
make eval     # end-to-end evals on the configured model: 3 runs per case, fails below 90%
make eval ARGS="--models google/gemma-4-26b-a4b-qat,qwen/qwen3-14b --only b"
make eval-langsmith   # same cases as a LangSmith experiment (dataset finance-chat-agent-golden)
```

`evals/golden_e2e.py` runs 49 cases (questions, exports, entry parsing, and behavior such as refusing to save a
what-if, asking about vague entries, ignoring instructions planted in data, and saying "I don't have that"). Every
answer is also checked for grounding: each $ amount and % must come from a tool result or the user's message.
Results by model are in `evals/BAKEOFF.md`.
`evals/langsmith_eval.py` runs the same cases and scoring as LangSmith experiments (one per model, each check its
own feedback score); `--local` is a dry run that uploads nothing.

## Privacy and security

- The server binds to `127.0.0.1` and rejects requests whose `Host` header isn't `localhost` or `127.0.0.1`
  (this blocks DNS-rebinding attacks from web pages you visit).
- **There is no login.** The server refuses to listen on anything but this computer unless you set
  `ALLOW_LAN=1`. Don't do that until you've put authentication and HTTPS in front of it, and set `HOST` and
  `ALLOWED_HOSTS`.
- Your real database is outside the project folder (see above) with owner-only permissions on the folder.
  Back up `finance.db` there; it is your only copy. Restores save a copy of your current data in a `backups`
  folder next to it, readable only by you.
- **Exports and backups are your data in plain files.** Your browser saves them, usually to Downloads. Every file the
  app makes is named `household-…`, so one rule can keep other software away from them.
- **Imports** are read in memory and never stored; only the rows you approve are saved. The review in progress
  disappears when the app restarts.
- **Using an AI coding assistant on this repo?** Keep it away from your data: deny reads of your data folder and
  of `~/Downloads/household-*`, and run the real server from your own terminal, not inside the assistant session,
  since the unauthenticated local API serves your data while it runs. For development sessions, start it with
  `FINANCE_DEMO=1 ./run.sh`: that mode never opens your real database, even if one exists. For Claude Code, for
  example, in `~/.claude/settings.json`:
  ```json
  { "permissions": { "deny": [
      "Read(~/Library/Application Support/HouseholdFinance/**)",
      "Read(~/Downloads/household-*)" ] },
    "sandbox": { "enabled": true, "filesystem": { "denyRead": [
      "~/Library/Application Support/HouseholdFinance", "~/Downloads/household-*" ] } } }
  ```
- **The assistant explains your own numbers; it is not financial advice.** The DTI reference points are general
  lending rules of thumb, and the retirement simulation is a planning aid.
- **LangSmith tracing (optional, for development).** If `.env` sets `LANGSMITH_TRACING=true` and a
  `LANGSMITH_API_KEY`, chat turns, model calls and tool calls are sent to LangSmith, a cloud service. This only
  happens on demo/synthetic data (`FINANCE_DEMO=1`, `data/demo.db`, the evals), and it switches off for the rest of
  the run as soon as anyone imports a file, restores a backup or starts their own database, since those may bring
  in real data. Your real data is never traced unless you also set `LANGSMITH_ALLOW_REAL_DATA=1`. Copy
  `.env.example` to `.env` to start; `.env` is gitignored.

## Optional: chat agent

`agent.py` is a terminal chat agent that talks to a model running on your machine (LM Studio or Ollama,
OpenAI-compatible API). The model never does arithmetic: it picks a tool and `calc.py` computes every number.

```bash
python agent.py --db data/demo.db --verbose   # demo data; omit --db for your real data
python evals/golden_e2e.py --models google/gemma-4-26b-a4b-qat,qwen/qwen3-14b --repeat 3   # compare models (--only q, e, f or b)
```

Add `--provider ollama --model qwen3:14b` to try another server for one run. The web UI's assistant uses the same agent.

## Roadmap

- Net-worth snapshots over time
- Retirement assumptions per account
- Optional login and HTTPS for phone access over home Wi-Fi

## License

MIT. See `LICENSE`.
