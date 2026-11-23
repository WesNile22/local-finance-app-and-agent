"""Run the golden eval cases as LangSmith experiments, one per model.

Reuses the cases and scoring in golden_e2e.py (all_cases, run_case); nothing is copied. Every case runs on the
synthetic household, so only fake data reaches LangSmith. Each check (right_tool, right_number, grounded, ...)
becomes its own feedback score, plus an overall "pass".

    python evals/langsmith_eval.py --sync                         # push the cases as dataset finance-chat-agent-golden
    python evals/langsmith_eval.py --models google/gemma-4-26b-a4b-qat,qwen/qwen3-14b
    python evals/langsmith_eval.py --local --ids q02,b02          # dry run: nothing uploaded, no API key needed
"""
from __future__ import annotations

import argparse
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "evals"))

import agent  # noqa: E402
import golden_e2e as g  # noqa: E402
import llm_config  # noqa: E402
import tracing  # noqa: E402

DATASET = "finance-chat-agent-golden"
DESCRIPTION = ("Golden cases for the household finance chat agent (synthetic household only). "
               "Expected numbers are computed from calc.py at run time. Synced from evals/golden_e2e.py.")


def example_inputs(case: g.Case) -> dict:
    return {"case_id": case.id, "category": case.category, "turns": list(case.turns)}


def sync(client, cases) -> str:
    """Make the dataset match the code: update changed cases, add new ones, remove ones that no longer exist.
    Examples are kept (not recreated) when a case is unchanged, so earlier experiments still line up."""
    if client.has_dataset(dataset_name=DATASET):
        ds = client.read_dataset(dataset_name=DATASET)
    else:
        ds = client.create_dataset(DATASET, description=DESCRIPTION)
    existing = {}
    for ex in client.list_examples(dataset_id=ds.id):
        cid = (ex.metadata or {}).get("case_id") or (ex.inputs or {}).get("case_id")
        existing.setdefault(cid, []).append(ex)
    wanted = {c.id: c for c in cases}
    created = updated = unchanged = 0
    new = []
    for cid, case in wanted.items():
        inputs, meta = example_inputs(case), {"case_id": case.id, "category": case.category}
        if cid not in existing:
            new.append({"inputs": inputs, "metadata": meta})
            created += 1
            continue
        ex = existing[cid][0]
        if ex.inputs != inputs or (ex.metadata or {}).get("category") != case.category:
            client.update_example(ex.id, inputs=inputs, metadata=meta)
            updated += 1
        else:
            unchanged += 1
    if new:
        client.create_examples(dataset_id=ds.id, examples=new)
    stale = [ex.id for cid, exs in existing.items() for ex in (exs if cid not in wanted else exs[1:])]
    if stale:
        client.delete_examples(stale)
    print(f"Dataset {DATASET}: {created} added, {updated} updated, {unchanged} unchanged, {len(stale)} removed "
          f"({len(wanted)} cases).")
    return DATASET


def make_target(model: str, base_url: str, cases_by_id: dict):
    def target(inputs: dict) -> dict:
        r = g.run_case(cases_by_id[inputs["case_id"]], model, base_url)
        return {k: r[k] for k in ("answer", "pass", "checks", "fails", "tools", "proposed", "seconds", "error")}
    return target


def checks_evaluator(outputs: dict) -> dict:
    """One feedback score per check, plus the overall pass."""
    results = [{"key": name, "score": int(ok)} for name, ok in sorted((outputs.get("checks") or {}).items())]
    results.append({"key": "pass", "score": int(bool(outputs.get("pass"))),
                    "comment": "; ".join(outputs.get("fails") or []) or None})
    return {"results": results}


def local_examples(cases):
    """Dataset examples built in memory, for --local runs that never contact LangSmith."""
    from langsmith import schemas
    ds_id = uuid.uuid5(uuid.NAMESPACE_URL, DATASET)
    return [schemas.Example(id=uuid.uuid5(ds_id, c.id), dataset_id=ds_id, inputs=example_inputs(c),
                            outputs={}, metadata={"case_id": c.id, "category": c.category}) for c in cases]


def experiment_prefix(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", model) + "-" + agent.PROMPT_VERSION


def run_experiment(client, model: str, cfg: llm_config.LLMConfig, cases, repeat: int, local: bool):
    from langsmith import evaluate
    target = make_target(model, cfg.base_url, {c.id: c for c in cases})
    if local:
        data = local_examples(cases)
    else:
        wanted = {c.id for c in cases}
        data = [ex for ex in client.list_examples(dataset_name=DATASET)
                if (ex.metadata or {}).get("case_id") in wanted]
    results = evaluate(target, data=data, evaluators=[checks_evaluator], client=client,
                       experiment_prefix=experiment_prefix(model), max_concurrency=1, num_repetitions=repeat,
                       upload_results=not local,
                       metadata={"model": model, "provider": cfg.provider, "base_url": cfg.base_url,
                                 "prompt_version": agent.PROMPT_VERSION, "source": "langsmith_eval"})
    rows = list(results)
    passed = sum(bool(r["run"].outputs and r["run"].outputs.get("pass")) for r in rows)
    name = getattr(results, "experiment_name", "(local)")
    print(f"{model}: {passed}/{len(rows)} runs passed. Experiment: {name if not local else '(local, not uploaded)'}")
    return {"model": model, "experiment": None if local else name, "passed": passed, "runs": len(rows)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--sync", action="store_true", help=f"push the cases to dataset {DATASET}")
    ap.add_argument("--models", help="comma-separated model ids to run as experiments")
    ap.add_argument("--provider", choices=sorted(llm_config.PROVIDERS))
    ap.add_argument("--base-url")
    ap.add_argument("--only", choices=sorted(g.CATEGORIES))
    ap.add_argument("--ids", help="comma-separated case ids")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--local", action="store_true", help="dry run: nothing uploaded, no API key needed")
    a = ap.parse_args(argv)
    if not (a.sync or a.models or a.local):
        ap.error("nothing to do: pass --sync, --models, or --local")
    cfg = llm_config.load(a.provider, base_url=a.base_url)
    cases = g.all_cases(a.only, set(a.ids.split(",")) if a.ids else None)

    from langsmith import Client
    if a.local:
        tracing.configure(real_data=False)
        tracing.disable()  # a dry run uploads nothing, traces included
        client = Client(api_key="local-dry-run", api_url="http://127.0.0.1:9", auto_batch_tracing=False)
    else:
        if not tracing.configure(real_data=False):
            print(f"LangSmith is off: {tracing.status()['reason']}. Use --local for a dry run.")
            return 2
        client = Client()
    if a.sync:
        if a.local:
            print("--sync needs LangSmith; skipped in a --local run.")
        else:
            sync(client, g.all_cases())  # the whole set, whatever --only/--ids say
    out = [run_experiment(client, m.strip(), cfg, cases, a.repeat, a.local)
           for m in (a.models or ("" if a.sync and not a.local else cfg.model)).split(",") if m.strip()]
    for r in out:
        if r["passed"] < r["runs"]:
            print(f"  {r['model']}: {r['runs'] - r['passed']} failed runs; see the experiment for details.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
