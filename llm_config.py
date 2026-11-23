"""Which local model server the app talks to: LM Studio (default) or Ollama.

Settings, highest priority first:
  1. command-line flags (--provider, --model, --base-url) where a script offers them
  2. LLM_BASE_URL, then LLM_MODEL_LMSTUDIO / LLM_MODEL_OLLAMA (for the active provider), then LLM_MODEL
  3. LLM_PROVIDER=lmstudio|ollama picks the server's default URL and model
  4. built-in defaults: LM Studio at http://127.0.0.1:1234/v1

Values can live in .env (gitignored) or the environment; the environment wins over .env.
The per-provider model beats LLM_MODEL because the two servers name the same model differently
(LM Studio "qwen/qwen3-14b", Ollama "qwen3:14b"), so switching LLM_PROVIDER needs no other edit.

    python llm_config.py            # show the active settings
    python llm_config.py --check    # is the server up, is the model there, does a tool call work?
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
except ImportError:  # optional; plain environment variables still work
    pass

PROVIDERS = {
    "lmstudio": {"label": "LM Studio", "base_url": "http://127.0.0.1:1234/v1", "model": "google/gemma-4-26b-a4b-qat"},
    "ollama": {"label": "Ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen3:14b"},
}
DEFAULT_PROVIDER = "lmstudio"
MIN_CONTEXT = 8192


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    base_url: str
    model: str

    @property
    def label(self) -> str:
        return PROVIDERS[self.provider]["label"]

    @property
    def server_root(self) -> str:
        """Base URL without the trailing /v1, for each server's native API."""
        url = self.base_url.rstrip("/")
        return url[:-3] if url.endswith("/v1") else url

    def describe(self) -> str:
        return f"{self.label} at {self.base_url}, model {self.model}"

    def as_dict(self) -> dict:
        return {"provider": self.provider, "label": self.label, "base_url": self.base_url, "model": self.model}


def load(provider: str | None = None, model: str | None = None, base_url: str | None = None,
         environ: dict | None = None) -> LLMConfig:
    """Resolve the settings. Arguments are command-line overrides; None means "not given"."""
    env = os.environ if environ is None else environ
    p = (provider or env.get("LLM_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
    if p not in PROVIDERS:
        raise ValueError(f"Unknown LLM provider '{p}'. Use one of: {', '.join(PROVIDERS)}.")
    m = model or env.get(f"LLM_MODEL_{p.upper()}") or env.get("LLM_MODEL") or PROVIDERS[p]["model"]
    url = base_url or env.get("LLM_BASE_URL") or PROVIDERS[p]["base_url"]
    return LLMConfig(provider=p, base_url=url.rstrip("/"), model=m.strip())


# ---------- the --check command ----------

def _get_json(url: str, timeout: float = 5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def list_models(cfg: LLMConfig) -> list[str]:
    return [m["id"] for m in _get_json(f"{cfg.base_url}/models").get("data", [])]


def context_length(cfg: LLMConfig) -> tuple[int | None, str]:
    """(tokens or None, note). Each server reports the loaded window on its own native API."""
    if cfg.provider == "lmstudio":
        info = _get_json(f"{cfg.server_root}/api/v0/models/{quote(cfg.model, safe='/')}")
        if info.get("state") != "loaded":
            return None, f"not loaded yet (state: {info.get('state', 'unknown')}); LM Studio loads it on first use"
        return info.get("loaded_context_length"), "loaded"
    running = _get_json(f"{cfg.server_root}/api/ps").get("models", [])
    for m in running:
        if cfg.model in (m.get("name"), m.get("model")):
            return m.get("context_length"), "loaded"
    return None, "not loaded yet; Ollama loads it on first use"


def check(cfg: LLMConfig) -> bool:
    """Print a report. Returns True when everything needed for chat works."""
    ok = True
    print(f"Model server: {cfg.describe()}")

    try:
        ids = list_models(cfg)
    except Exception as e:  # noqa: BLE001 - any failure means "can't reach it"
        print(f"  FAIL  can't reach {cfg.base_url}/models ({e}).")
        print(f"        Start {cfg.label}'s server" + (" (Developer tab > Start Server)." if cfg.provider == "lmstudio"
                                                       else ": ollama serve"))
        return False
    print(f"  ok    server reachable ({len(ids)} models listed)")
    if cfg.model not in ids:
        print(f"  FAIL  model '{cfg.model}' isn't listed. The server lists:")
        for i in ids:
            print(f"          {i}")
        var = f"LLM_MODEL_{cfg.provider.upper()}"
        print(f"        Set {var}=<one of these> in .env.")
        return False
    print(f"  ok    model '{cfg.model}' is available")

    try:
        tokens, note = context_length(cfg)
    except Exception as e:  # noqa: BLE001
        tokens, note = None, f"couldn't read it ({e})"
    if tokens is None:
        print(f"  ??    context window: {note}. Run --check again after the first chat to see it.")
    elif tokens < MIN_CONTEXT:
        ok = False
        print(f"  WARN  context window is {tokens:,} tokens; the app needs at least {MIN_CONTEXT:,}.")
        if cfg.provider == "ollama":
            print("        Ollama can't change it per request. Restart it with a bigger window:")
            print("          OLLAMA_CONTEXT_LENGTH=16384 ollama serve")
        else:
            print("        In LM Studio, reload the model with a larger Context Length (16384 or more).")
    else:
        print(f"  ok    context window {tokens:,} tokens")

    ok = _check_tool_round_trip(cfg) and ok
    print("All good." if ok else "Some checks failed; see above.")
    return ok


def _check_tool_round_trip(cfg: LLMConfig) -> bool:
    import time

    import agent
    import calc
    from seed_synthetic import make

    conn = make(":memory:")  # synthetic household; nothing real is read
    expected = f"{calc.get_scenario_summary(conn)['dti'] * 100:.1f}%"
    messages = [agent.system_message(), {"role": "user", "content": "What's our DTI?"}]
    print("  ...   asking \"What's our DTI?\" on the synthetic household (can take a minute on first load)")
    t = time.time()
    try:
        answer, trace = agent.run_turn(conn, messages, lambda *_: False, model=cfg.model, base_url=cfg.base_url)
    except Exception as e:  # noqa: BLE001
        print(f"  FAIL  chat request failed: {e}")
        return False
    secs = time.time() - t
    tools = [t["tool"] for t in trace]
    if not tools:
        print(f"  FAIL  the model answered without calling a tool ({secs:.0f}s): {answer[:160]!r}")
        return False
    if expected not in answer:
        print(f"  FAIL  called {', '.join(tools)} but the answer doesn't say {expected} ({secs:.0f}s): {answer[:160]!r}")
        return False
    print(f"  ok    tool call round trip: {', '.join(tools)} -> {expected} ({secs:.0f}s)")
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Show or check the local model server settings.")
    ap.add_argument("--check", action="store_true", help="contact the server and run one tool call")
    ap.add_argument("--model-id", action="store_true", help="print only the model id (for scripts)")
    ap.add_argument("--provider", choices=sorted(PROVIDERS))
    ap.add_argument("--model")
    ap.add_argument("--base-url")
    a = ap.parse_args(argv)
    try:
        cfg = load(a.provider, a.model, a.base_url)
    except ValueError as e:
        print(e)
        return 2
    if a.model_id:
        print(cfg.model)
        return 0
    if not a.check:
        print(cfg.describe())
        return 0
    sys.path.insert(0, str(ROOT))
    return 0 if check(cfg) else 1


if __name__ == "__main__":
    raise SystemExit(main())
