# Running a local model

This guide is for people who have never run an AI model on their own computer. By the end, the app's assistant
will be answering questions with a model that runs entirely on your machine, with no account, API key or internet
connection needed after the download.

## The idea in 60 seconds

A **local model** is a file of a few gigabytes that holds a language model's weights. A **model server** app (LM
Studio or Ollama) loads that file into memory and exposes it at a web address on your own computer, such as
`http://127.0.0.1:1234/v1`. It speaks the same API format as OpenAI's, so any app that can talk to OpenAI can
talk to it instead.

```mermaid
flowchart LR
    app["Household Finance<br/>(agent.py)"] -->|"POST /v1/chat/completions<br/>messages + tool schemas"| server["LM Studio or Ollama<br/>127.0.0.1"]
    server --> weights[("Model file<br/>~16 GB in memory")]
    server -->|"reply or tool call"| app
```

**Tool calling** is what lets a model do useful work here. The app sends the model a list of 14 tools
(`get_scenario_summary`, `what_if`, `add_entry`, ...). Instead of answering straight away, the model can reply
"call `get_scenario_summary`". The app runs that tool, sends the result back, and the model writes its answer from
that result. Not every model handles tools well, which is why this project has [evals](EVALS.md).

## What you need

| Your machine | Suggested model | Notes |
|---|---|---|
| Mac with 24 GB+ unified memory (M-series) | `google/gemma-4-26b-a4b-qat` | The default and the most accurate in the [bake-off](../evals/BAKEOFF.md) (96%). Uses about 16 GB, so close other models first. It also reads receipt images. |
| Less memory than that | `qwen/qwen3-14b` (`qwen3:14b` in Ollama) | A smaller download. In the bake-off it was slower (about 66 s per case) and less accurate (65%), but it's fine for trying things out. |
| Something else | Any model your server lists that supports tool calling | Run `make eval` to see how it does. |

Expect answers to take seconds, not milliseconds. In the bake-off, gemma took a median of about 20 seconds per case
on a 24 GB Mac.

## Option A: LM Studio (recommended for first-timers)

LM Studio is a desktop app with a model browser and a one-click server.

1. **Install** it from [lmstudio.ai](https://lmstudio.ai).
2. **Download the model.** Open the search (Discover) tab, search for `gemma-4-26b-a4b-qat`, and download it.
3. **Load it with enough context.** When you load the model, set **Context Length** to **16384**. The app's
   instructions and tool list take about 3,600 tokens, and conversations grow from there. The minimum is 8,192.
4. **Start the server.** In the **Developer** tab, click **Start Server**. It listens on
   `http://127.0.0.1:1234/v1`, which is the app's default, so nothing else needs setting.
5. **Check it** from the project folder:
   ```bash
   make check
   ```

## Option B: Ollama (command line)

Ollama is a small background service you drive from the terminal.

1. **Install** it from [ollama.com](https://ollama.com).
2. **Start it with a bigger context window.** Ollama's default window is small, and the app can't change it per
   request, so set it when you start the server:
   ```bash
   OLLAMA_CONTEXT_LENGTH=16384 ollama serve
   ```
3. **Download a model** in a second terminal:
   ```bash
   ollama pull qwen3:14b
   ```
4. **Point the app at Ollama.** Copy the settings template and set the provider:
   ```bash
   cp .env.example .env
   ```
   Then, in `.env`:
   ```bash
   LLM_PROVIDER=ollama
   LLM_MODEL_OLLAMA=qwen3:14b
   ```
5. **Check it:**
   ```bash
   make check
   ```

> **Why two model settings?** LM Studio and Ollama name the same model differently (`qwen/qwen3-14b` vs
> `qwen3:14b`). With one setting per server, switching servers means changing only `LLM_PROVIDER`.

## Reading `make check`

`make check` runs `python llm_config.py --check`, which tests the whole path end to end on the fake household.
A healthy run looks like this (your model count and timing will differ):

```text
Model server: LM Studio at http://127.0.0.1:1234/v1, model google/gemma-4-26b-a4b-qat
  ok    server reachable (3 models listed)
  ok    model 'google/gemma-4-26b-a4b-qat' is available
  ok    context window 16,384 tokens
  ...   asking "What's our DTI?" on the synthetic household (can take a minute on first load)
  ok    tool call round trip: get_scenario_summary -> 33.5% (20s)
All good.
```

| If you see | Do this |
|---|---|
| `can't reach .../models` | The server isn't running. LM Studio: Developer tab > Start Server. Ollama: `ollama serve`. |
| `model '...' isn't listed` | It prints the ids the server does have. Copy one into `LLM_MODEL_LMSTUDIO` or `LLM_MODEL_OLLAMA` in `.env`. |
| `context window is 4,096 tokens` | LM Studio: reload the model with a larger Context Length. Ollama: restart with `OLLAMA_CONTEXT_LENGTH=16384 ollama serve`. |
| `context window: not loaded yet` | Normal before first use; the server loads the model on the first request. Run the check again. |
| `answered without calling a tool` | The model doesn't handle tool calling well. Try another model and compare with `make eval`. |
| `called ... but the answer doesn't say ...` | The model used a tool but misreported the number. The [evals](EVALS.md) measure exactly this. |

## Trying it out

- **In the browser:** `./run.sh`, then the chat button or `/`. Try *"What's our DTI?"*, *"If childcare dropped to
  $900 a month, what's our new total spend? Don't save it."* or *"Spent about $40 on misc stuff Sunday"*.
- **In the terminal**, with each tool call shown:
  ```bash
  python agent.py --db data/demo.db --verbose
  ```
- **A different model for one run**, without editing `.env`:
  ```bash
  python agent.py --db data/demo.db --provider ollama --model qwen3:14b
  ```

Settings are read in this order: command-line flags, then environment variables, then `.env`, then the built-in
defaults. `python llm_config.py` (without `--check`) prints what's active, and so does the app's startup line.

## Next: measure it

A model that answered one question correctly may still fail the next ten. The [evals guide](EVALS.md) shows how to
score any model on 49 realistic cases and look through every run in LangSmith.
