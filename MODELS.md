# Wala Wili — LLM Models & Switching Guide

Your project supports **four providers**, switched by one line in `config.ini`.
The default is now **`local`** (free testing); a client flips it to a paid API:

```ini
[llm]
provider = local      # local | gemini | claude
```

| provider | what it is | when to use |
|---|---|---|
| `local`  | a model running on your Mac via `mlx_lm.server` (Apple Silicon only) | **free testing** of itinerary quality |
| `gemini` | Google Gemini cloud API (cheapest paid) | client deployment |
| `claude` | Anthropic Claude cloud API | client deployment |
| *(auto)* `fallback` | no LLM — rules-based scheduling | always on as a safety net if the chosen provider is unreachable |

> The cloud providers and the fallback are **never removed**. `local` is only for
> measuring how well a given LLM generates itineraries before paying for a service.
> When you hand this to a client, they just set `provider = gemini` (or `claude`)
> and add their key — no other change.

---

## Local testing = two processes in parallel

You run two terminals. They're independent; if the model server is down, Flask
simply logs it and uses the rules-based fallback.

```
Terminal 1:  local model server  ->  http://localhost:8080   (the model)
Terminal 2:  python run.py        ->  http://localhost:8000   (your backend + test page)
```

`provider = local` is the **default** in `config.ini`, and `local_model = auto`
means Flask asks the server which model is loaded - so you usually don't touch
config at all.

### Option A — LM Studio (GUI, easiest)
1. Download a model in LM Studio (e.g. Qwen3-14B 4-bit).
2. Open the **Developer / Local Server** tab, set the port to **8080**, Start Server.
3. That's it - `config.ini` already points at `http://localhost:8080/v1` with
   `local_model = auto`. Run `python run.py` in Terminal 2.

> LM Studio's default port is 1234. Either set it to 8080 in LM Studio, or change
> `local_base_url` in `config.ini` to match the port LM Studio shows.

### Option B — Apple MLX (command line)
```bash
pip install mlx-lm
./run_local_model.sh qwen14        # see table below; prints the config lines
```
Then run `python run.py` in Terminal 2.

When it works, the API response shows `"provider_used": "local"`. Models download
automatically on first use and are cached in `~/.cache/huggingface`.

---

## Models to try on your MacBook Pro M5 / 24 GB

All live under `mlx-community/` on Hugging Face. With 24 GB you can run up to
~14B at 4-bit comfortably. Start small to confirm the loop, then go bigger for
quality.

| Shortcut | Model | ~Size | Notes |
|---|---|---|---|
| `llama3`  | `Llama-3.2-3B-Instruct-4bit`        | ~1.8 GB | Fastest. Quick smoke test; weakest at strict JSON. |
| `qwen4`   | `Qwen3-4B-Instruct-2507-4bit`       | ~2.5 GB | **Default.** Non-thinking → clean JSON. Great starting point. |
| `phi4`    | `Phi-4-mini-4bit`                   | ~2.3 GB | Strong reasoning for its size; good to compare. |
| `qwen8`   | `Qwen3-8B-4bit`                     | ~4.3 GB | Excellent all-rounder. *Thinking* model — may emit `<think>` tags (parser tolerates it). |
| `llama8`  | `Meta-Llama-3.1-8B-Instruct-4bit`   | ~4.5 GB | Very well-tested; reliable JSON. |
| `qwen14`  | `Qwen3-14B-4bit`                    | ~8 GB   | **Recommended for you** — best quality that still runs fast with headroom. |

> Repo names drift over time. If a download 404s, browse
> https://huggingface.co/mlx-community and search the family name (e.g. "Qwen3-14B").

---

## Switching models

1. Stop the server in Terminal 1 (`Ctrl+C`).
2. Restart it with the new model: `./run_local_model.sh qwen8`
3. Update `local_model` in `config.ini` to the **same** model path.
4. Restart `python run.py` (Terminal 2) so it reloads config.

The script always prints the matching `config.ini` line, so step 3 is copy-paste.

---

## Troubleshooting: "thinking" models (Qwen3, etc.)

Symptom: generation times out and every day falls back to rules-based mode; the
LM Studio log shows `"content": ""` with most tokens under `reasoning_content`.

Cause: Qwen3 (and similar) are *thinking* models - they reason at length before
answering, and can spend the entire token budget thinking, returning empty
content. The backend already mitigates this for `provider = local`: it appends
`/no_think`, sets `enable_thinking: false`, forces `response_format: json_object`,
and reads `reasoning_content` as a last resort.

If you still see empty answers, switch to a **non-thinking** model - the smoothest
for this task:
- `mlx-community/Qwen3-4B-Instruct-2507-4bit`  (the `-Instruct-2507` line is non-thinking)
- `mlx-community/Meta-Llama-3.1-8B-Instruct-4bit`

In LM Studio you can also turn off "thinking" in the model's settings, or raise
the max tokens so it has room to both think and answer.

## Comparing local vs. cloud quality

The point of `local` is to judge whether an LLM meaningfully improves itineraries
over the rules-based fallback, and which model size is "good enough". Expect:
cloud models follow the "pick only from these places, strict JSON" instruction
more reliably and write richer day descriptions; small local models are blander
and occasionally drop to fallback on a bad JSON response. Because places come
from Google (not the model), even a 4–8B local model produces usable results —
the model only selects, orders, and describes.
