---
name: wala-wili-run-ops
description: Running, configuring and deploying the Wala Wili backend - config.ini (keys, weights, planning mode), running locally vs Docker, the LLM providers, and the local-model workflow (LM Studio / Apple MLX via run_local_model.sh, switching models). Use this skill for setup/ops tasks: "how do I run it", "switch the model", "use LM Studio/Gemini/Claude", "what config controls X", "Docker", "demo on my phone / same WiFi", or any change to config.py / config.ini.example / Dockerfile / run scripts. Trigger it whenever the task is about operating the project rather than its application logic.
---

# Wala Wili — Run, Config & Ops

## Run locally
```bash
pip install -r requirements.txt
cp config.ini.example config.ini    # then add your keys
python run.py                        # http://localhost:8000
```
`run.py` exposes `app`; in Docker, gunicorn imports `run:app`.

## Docker
```bash
cp config.ini.example config.ini
docker compose up --build            # mounts config.ini read-only
```

## Config (`app/config.py` reads `config.ini`; env overrides = SECTION_KEY)
- `[google_maps] api_key` — needs Geocoding, Places API (New), Routes; the test
  page map also needs Maps JavaScript + Directions.
- `[llm] provider` = `local` (default) | `gemini` | `claude`.
  - local: `local_base_url` (default http://localhost:8080/v1), `local_model`
    (default `auto` = detect loaded model), `local_timeout`.
  - cloud: `gemini_api_key`/`gemini_model`, `claude_api_key`/`claude_model`.
- `[itinerary]`: `stops_per_day`, `candidate_categories`, `slider_threshold`,
  `score_slider_weight`/`score_rating_weight`/`score_popularity_weight`,
  `allow_fallback`, `planning_mode` (bucket|plan), `bucket_candidate_multiplier`,
  `pool_size`, `plan_repair`.
- `[server]`: `host` (0.0.0.0), `port` (8000), `debug`, `log_level`.

`config.ini` is gitignored (holds keys); `config.ini.example` is committed.

## Local model workflow (free testing; Apple Silicon for MLX)
Two processes in parallel:
```
Terminal 1: model server  -> http://localhost:8080   (LM Studio or MLX)
Terminal 2: python run.py -> http://localhost:8000
```
- **LM Studio**: load a model, start its local server, set the port to 8080 (or
  change `local_base_url` to its port). `local_model=auto` auto-detects.
- **MLX**: `pip install mlx-lm`, then `./run_local_model.sh qwen14` (shortcuts:
  llama3, qwen4, phi4, qwen8, llama8, qwen14). It prints the matching config lines.
- Full guide + model table is in `MODELS.md`.
- A working itinerary shows `"provider_used":"local"`. If the server is down it
  logs the error and uses the rules fallback.

## Switching to a client (paid) provider
Set `[llm] provider = gemini` (or `claude`) and add the key. No code change.

## Demo over WiFi (phone -> your machine)
Phone connects to Python at the machine's LAN IP, e.g. `http://192.168.x.x:8000`
(Python already binds `0.0.0.0`; allow port 8000 in the firewall). Python then
calls the local model at `127.0.0.1:8080` itself — that hop is on the same
machine, so there's NO CORS issue and the model needn't be network-exposed.

## Deploy notes
- Flask backend runs on any host (Railway/Render/Fly/Cloud Run/etc.); for a
  client, use `provider=gemini|claude` (no GPU needed).
- MLX is Apple-Silicon only; to self-host open models on a Linux GPU use Ollama/
  vLLM (also OpenAI-compatible) and point `local_base_url` at it.

## Debugging
Colored, timestamped terminal logs ARE the debug report — every pipeline stage
logs (`STAGE geocode`, `STAGE discovery`, `STAGE clustering`, ...). The response
also carries `debug.stages`.
