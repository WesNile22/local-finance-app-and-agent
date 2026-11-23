"""Model-server settings and the LM Studio / Ollama response differences, with canned responses (no server).

    python evals/test_llm_config.py
"""
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent  # noqa: E402
import chat  # noqa: E402
import llm_config  # noqa: E402
from llm_config import load  # noqa: E402
from seed_synthetic import make  # noqa: E402


# ---------- settings ----------

def test_default_is_lm_studio():
    c = load(environ={})
    assert (c.provider, c.base_url, c.model) == ("lmstudio", "http://127.0.0.1:1234/v1", "google/gemma-4-26b-a4b-qat")


def test_provider_picks_ollama_url_and_model():
    c = load(environ={"LLM_PROVIDER": "Ollama"})
    assert (c.provider, c.base_url, c.model) == ("ollama", "http://127.0.0.1:11434/v1", "qwen3:14b")
    assert c.server_root == "http://127.0.0.1:11434"


def test_per_provider_model_beats_generic_model():
    env = {"LLM_MODEL": "generic", "LLM_MODEL_LMSTUDIO": "qwen/qwen3-14b", "LLM_MODEL_OLLAMA": "qwen3:14b"}
    assert load(environ=env).model == "qwen/qwen3-14b"
    assert load(environ={**env, "LLM_PROVIDER": "ollama"}).model == "qwen3:14b"
    assert load(environ={"LLM_MODEL": "generic", "LLM_PROVIDER": "ollama"}).model == "generic"


def test_base_url_override_and_trailing_slash():
    c = load(environ={"LLM_PROVIDER": "ollama", "LLM_BASE_URL": "http://localhost:9999/v1/"})
    assert c.base_url == "http://localhost:9999/v1" and c.provider == "ollama"


def test_flags_beat_environment():
    env = {"LLM_PROVIDER": "lmstudio", "LLM_MODEL_OLLAMA": "env-model", "LLM_BASE_URL": "http://localhost:1/v1"}
    c = load("ollama", "flag-model", "http://localhost:2/v1", environ=env)
    assert (c.provider, c.model, c.base_url) == ("ollama", "flag-model", "http://localhost:2/v1")
    assert load("ollama", environ=env).model == "env-model"


def test_empty_values_fall_back_to_defaults():
    c = load(environ={"LLM_PROVIDER": "", "LLM_MODEL": "", "LLM_BASE_URL": ""})
    assert (c.provider, c.model) == ("lmstudio", "google/gemma-4-26b-a4b-qat")


def test_unknown_provider_is_refused():
    try:
        load(environ={"LLM_PROVIDER": "vllm"})
        assert False
    except ValueError as e:
        assert "lmstudio" in str(e) and "ollama" in str(e)


def test_use_config_repoints_every_caller():
    old = agent.CONFIG
    try:
        agent.use_config(load("ollama", environ={}))
        assert agent.BASE_URL == "http://127.0.0.1:11434/v1" and agent.MODEL == "qwen3:14b"
        assert agent.PROVIDER == "ollama" and chat.model_status()["provider"] == "ollama"
    finally:
        agent.use_config(old)


# ---------- response differences ----------

def test_object_arguments_become_a_string_and_missing_id_is_filled():
    raw = {"role": "assistant", "content": "",
           "tool_calls": [{"function": {"name": "get_scenario_summary", "arguments": {"scenario": "Baseline"}}}]}
    m = agent.normalize_message(raw)
    call = m["tool_calls"][0]
    assert call["function"]["arguments"] == '{"scenario": "Baseline"}'
    assert call["id"].startswith("call_") and call["type"] == "function"


def test_string_arguments_and_ids_are_kept():
    raw = {"content": None, "tool_calls": [{"id": "abc", "function": {"name": "list_scenarios", "arguments": "{}"}}]}
    call = agent.normalize_message(raw)["tool_calls"][0]
    assert call["id"] == "abc" and call["function"]["arguments"] == "{}"


def test_missing_arguments_become_empty_object():
    call = agent.normalize_message({"tool_calls": [{"function": {"name": "list_scenarios"}}]})["tool_calls"][0]
    assert call["function"]["arguments"] == "{}"


def test_reasoning_is_removed():
    assert agent.strip_reasoning("<think>add it up</think>Your DTI is 33.5%.") == "Your DTI is 33.5%."
    assert agent.strip_reasoning("adding it up\n</think>\n\nYour DTI is 33.5%.") == "Your DTI is 33.5%."
    assert agent.strip_reasoning("<think>never finished") == ""
    m = agent.normalize_message({"content": "Done.", "reasoning": "secret", "reasoning_content": "secret"})
    assert m == {"role": "assistant", "content": "Done."}


def test_tool_call_written_as_text_is_recovered():
    m = agent.normalize_message({"content": '<think>hmm</think><tool_call>{"name": "get_scenario_summary", '
                                            '"arguments": {}}</tool_call>'})
    assert [c["function"]["name"] for c in m["tool_calls"]] == ["get_scenario_summary"] and m["content"] == ""
    m = agent.normalize_message({"content": '```json\n{"name": "compare_scenarios", "parameters": {"a": "x"}}\n```'})
    assert m["tool_calls"][0]["function"]["arguments"] == '{"a": "x"}'


def test_unknown_or_prose_tool_calls_are_not_recovered():
    for text in ['{"name": "delete_everything", "arguments": {}}',
                 '<tool_call>{"name": "rm_rf", "arguments": {}}</tool_call>',
                 'Your DTI is 33.5%. {"name": "get_scenario_summary"} is the tool I used.',
                 '<tool_call>not json</tool_call>']:
        m = agent.normalize_message({"content": text})
        assert "tool_calls" not in m, text


def _canned(*messages):
    """Stand-in for urlopen that returns each canned chat completion in turn and records requests."""
    sent = []
    replies = iter(messages)

    def fake_urlopen(req, timeout=None):
        sent.append(json.loads(req.data))
        return io.BytesIO(json.dumps({"choices": [{"message": next(replies)}]}).encode())
    return fake_urlopen, sent


def test_ollama_style_turn_end_to_end():
    """Object arguments and no id from the server: the tool runs, and the history sent back is well-formed."""
    conn = make(":memory:")
    fake, sent = _canned(
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "get_scenario_summary", "arguments": {}}}]},
        {"role": "assistant", "content": "<think>33.5</think>Your DTI is 33.5%.", "reasoning": "x"})
    messages = [agent.system_message(), {"role": "user", "content": "What's our DTI?"}]
    with mock.patch("urllib.request.urlopen", fake):
        answer, trace = agent.run_turn(conn, messages, lambda *_: False, base_url="http://127.0.0.1:11434/v1")
    assert answer == "Your DTI is 33.5%." and [t["tool"] for t in trace] == ["get_scenario_summary"]
    history = sent[1]["messages"]
    call = history[2]["tool_calls"][0]
    assert isinstance(call["function"]["arguments"], str)
    assert history[3]["role"] == "tool" and history[3]["tool_call_id"] == call["id"]
    assert all("think" not in (m.get("content") or "") and "reasoning" not in m for m in messages)


def test_web_chat_session_handles_text_tool_call():
    conn = make(":memory:")
    fake, _ = _canned({"content": '<tool_call>{"name": "get_scenario_summary", "arguments": {}}</tool_call>'},
                      {"content": "Your DTI is 33.5%."})
    with mock.patch("urllib.request.urlopen", fake):
        out = chat.Session().send(conn, "What's our DTI?")
    assert out["answer"] == "Your DTI is 33.5%." and [t["tool"] for t in out["tools"]] == ["get_scenario_summary"]


# ---------- the --check command, against canned server replies ----------

def _check_with(cfg, responses, round_trip=True):
    def fake_get(url, timeout=5):
        for suffix, body in responses.items():
            if url.endswith(suffix):
                return body
        raise OSError(f"connection refused: {url}")
    out = io.StringIO()
    with mock.patch.object(llm_config, "_get_json", fake_get), \
         mock.patch.object(llm_config, "_check_tool_round_trip", lambda c: round_trip), redirect_stdout(out):
        ok = llm_config.check(cfg)
    return ok, out.getvalue()


def test_check_lists_ids_when_model_missing():
    cfg = load(environ={"LLM_MODEL": "qwen3-14b"})
    ok, text = _check_with(cfg, {"/v1/models": {"data": [{"id": "qwen/qwen3-14b"}]}})
    assert not ok and "qwen/qwen3-14b" in text and "LLM_MODEL_LMSTUDIO" in text


def test_check_reads_lm_studio_context():
    cfg = load(environ={})
    models = {"/v1/models": {"data": [{"id": cfg.model}]}}
    ok, text = _check_with(cfg, {**models, f"/api/v0/models/{cfg.model}": {"state": "loaded", "loaded_context_length": 4096}})
    assert not ok and "4,096" in text and "Context Length" in text
    ok, text = _check_with(cfg, {**models, f"/api/v0/models/{cfg.model}": {"state": "loaded", "loaded_context_length": 16384}})
    assert ok and "16,384" in text


def test_check_tells_ollama_users_how_to_raise_context():
    cfg = load(environ={"LLM_PROVIDER": "ollama"})
    ok, text = _check_with(cfg, {"/v1/models": {"data": [{"id": "qwen3:14b"}]},
                                 "/api/ps": {"models": [{"name": "qwen3:14b", "context_length": 4096}]}})
    assert not ok and "OLLAMA_CONTEXT_LENGTH=16384 ollama serve" in text


def test_check_reports_unreachable_server():
    ok, text = _check_with(load(environ={"LLM_PROVIDER": "ollama"}), {})
    assert not ok and "ollama serve" in text


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)} passed")
