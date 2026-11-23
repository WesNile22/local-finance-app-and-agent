"""evals/langsmith_eval.py without LangSmith or a model server: dry run, feedback shape, dataset sync.

    python evals/test_langsmith_eval.py
"""
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent  # noqa: E402
import calc  # noqa: E402
import langsmith_eval as le  # noqa: E402
import tracing  # noqa: E402
from seed_synthetic import make  # noqa: E402

DTI = f"{calc.get_scenario_summary(make(':memory:'))['dti'] * 100:.1f}%"


def scripted(messages, *a, **k):
    if not any(m["role"] == "tool" for m in messages):
        return {"content": "", "tool_calls": [{"id": "c1", "function": {"name": "get_scenario_summary",
                                                                        "arguments": "{}"}}]}
    return {"content": f"Your DTI is {DTI}."}


def test_local_dry_run_needs_no_server_and_uploads_nothing():
    agent.chat = scripted
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        assert le.main(["--local", "--ids", "q02,q16"]) == 0
    text = out.getvalue()
    assert "2 runs" in text and "local, not uploaded" in text, text
    assert not tracing.status()["enabled"]
    assert "127.0.0.1:9" not in err.getvalue(), err.getvalue()[-500:]  # no upload attempts to the dead endpoint


def test_each_check_is_its_own_feedback_score():
    fb = le.checks_evaluator({"pass": False, "checks": {"grounded": False, "right_tool": True},
                              "fails": ["grounded: $512"]})["results"]
    assert [(r["key"], r["score"]) for r in fb] == [("grounded", 0), ("right_tool", 1), ("pass", 0)]
    assert fb[-1]["comment"] == "grounded: $512"


def test_experiment_prefix_names_model_and_prompt():
    assert le.experiment_prefix("qwen/qwen3-14b") == f"qwen_qwen3-14b-{agent.PROMPT_VERSION}"


class FakeClient:
    def __init__(self, examples):
        self.examples = {e.id: e for e in examples}
        self.created, self.updated, self.deleted = [], [], []

    def has_dataset(self, dataset_name):
        return True

    def read_dataset(self, dataset_name):
        return SimpleNamespace(id="ds")

    def list_examples(self, dataset_id=None, dataset_name=None):
        return list(self.examples.values())

    def update_example(self, example_id, inputs=None, metadata=None):
        self.updated.append(example_id)

    def create_examples(self, dataset_id, examples):
        self.created += [e["inputs"]["case_id"] for e in examples]

    def delete_examples(self, ids):
        self.deleted += list(ids)


def _ex(eid, case, **inputs):
    base = le.example_inputs(case)
    return SimpleNamespace(id=eid, inputs={**base, **inputs},
                           metadata={"case_id": base["case_id"], "category": case.category})


def test_sync_updates_adds_and_removes_to_match_the_code():
    cases = le.g.all_cases(ids={"q01", "q02", "b02"})
    q01, q02 = cases[0], cases[1]
    gone = SimpleNamespace(id="old", inputs={"case_id": "zz9"}, metadata={"case_id": "zz9"})
    dup = _ex("dup", q01)
    client = FakeClient([_ex("e1", q01), _ex("e2", q02, turns=["an old wording"]), gone, dup])
    with redirect_stdout(io.StringIO()) as out:
        le.sync(client, cases)
    assert client.updated == ["e2"] and client.created == ["b02"] and sorted(client.deleted) == ["dup", "old"]
    assert "1 added, 1 updated, 1 unchanged, 2 removed" in out.getvalue()


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)} passed")
