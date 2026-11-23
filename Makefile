# One-command entry points. Model settings come from .env (see llm_config.py).
#   make test             unit tests, no model needed (CI runs this)
#   make check            is the model server up, is the model there, does a tool call work?
#   make eval             end-to-end evals against the configured server and model
#   make eval-langsmith   sync the LangSmith dataset, then an experiment for the configured model
#   make eval ARGS="--models a,b --repeat 3"    pass extra flags to golden_e2e.py

PY ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
TESTS = test_calc test_chat test_import test_export test_llm_config test_golden test_langsmith_eval test_server
ARGS ?=

.PHONY: test check eval eval-langsmith

test:
	@for t in $(TESTS); do \
	  out=$$($(PY) evals/$$t.py 2>&1) || { echo "$$out"; echo "FAILED: $$t"; exit 1; }; \
	  echo "$$t: $$(echo "$$out" | tail -1)"; \
	done

check:
	$(PY) llm_config.py --check

eval:
	$(PY) evals/golden_e2e.py --repeat 3 --threshold 0.9 $(ARGS)

# Sync the dataset, then one experiment (default: the configured model; ARGS="--models a,b" for others).
eval-langsmith:
	$(PY) evals/langsmith_eval.py --sync
	$(PY) evals/langsmith_eval.py --models "$$($(PY) llm_config.py --model-id)" $(ARGS)
