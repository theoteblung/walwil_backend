---
name: wala-wili-llm-providers
description: The Wala Wili LLM layer in app/services/llm_service.py - the provider-agnostic wrapper over local (LM Studio / Apple MLX), Gemini, and Claude, plus the rules fallback. Use this skill whenever working on model integration, prompts, JSON parsing of model output, switching/adding providers, the local-model "auto" model detection, thinking-model handling (Qwen /no_think), or the two planning prompts (per-day generate_day_plan vs whole-trip plan_itinerary). Trigger it for "the model returns empty/invalid JSON", "use a local model", "switch to Gemini/Claude", "let the LLM plan the whole trip", "add a new provider", or anything about how the model is called.
---

# Wala Wili — LLM Providers

`app/services/llm_service.py`. One `LLMService` with `provider` from config
(`local` default, `gemini`, `claude`). Everything routes through `_dispatch()`.

## Public methods
- `available()` — provider has a usable key (or, for `local`, a base URL).
- `generate_day_plan(day, context, candidates)` — **bucket mode**: pick/order/
  describe ONE day from its bucket; returns `{title, summary, stops:[...]}`.
- `plan_itinerary(context, pool, days)` — **plan mode**: assign the WHOLE pool
  across days; returns `{days:[{day_number,title,summary,stops:[place_id,...]}]}`.
- Prompts: `_build_prompt` (day) and `_build_plan_prompt` (trip). System prompt
  forbids inventing places and demands strict JSON.
- `_extract_json()` — tolerant parse (strips code fences, finds first `{..}`).

## Providers
- `_call_local()` — OpenAI-compatible POST to `local_base_url` (LM Studio or
  `mlx_lm.server`). No key needed. Handles **thinking models** (Qwen3): appends
  `/no_think`, sends `enable_thinking:false`, forces
  `response_format:{type:"json_object"}`, and falls back to `reasoning_content`
  if `content` is empty. `_resolve_local_model()` returns `local_model`, or when
  it's `auto`/blank queries `/v1/models` and uses the first loaded model.
- `_call_gemini()` / `_call_claude()` — lazy-import the SDK; cloud APIs for
  client deployment. Models from `gemini_model` / `claude_model`.
- **Fallback**: there is no `fallback` provider here — when `available()` is
  False (or a call raises `LLMError`), `ItineraryService` builds the day with its
  deterministic rules engine and labels `provider_used:"fallback"`.

## Config keys (config.ini [llm])
`provider`, `local_base_url` (default http://localhost:8080/v1), `local_model`
(default `auto`), `local_timeout`, `gemini_api_key`, `gemini_model`,
`claude_api_key`, `claude_model`. See wala-wili-run-ops + MODELS.md.

## Planning modes interaction
`config.planning_mode` (in [itinerary]) decides which method the service calls:
`bucket` -> `generate_day_plan` per day; `plan` -> `plan_itinerary` once. Plan
mode is the way to test whether a model can do heavy planning. See
wala-wili-itinerary-engine for the validation/repair around `plan_itinerary`.

## Common issues
- **Empty content / timeout, then fallback**: a thinking model spent its budget
  reasoning. Mitigations above are already applied for `local`; if it persists,
  use a non-thinking instruct model (e.g. `Qwen3-4B-Instruct-2507`) or raise the
  token budget. Cloud models don't have this problem.
- **Hallucinated places**: the prompt whitelists place_ids, and the service drops
  any id not in the candidate set (`_day_from_llm` / `_validate_plan`), so a bad
  model degrades gracefully rather than inventing venues.
- **Adding a provider**: add a `_call_<x>()`, branch in `_dispatch()`, extend
  `available()`, and add config keys. Keep the strict-JSON contract.

## Testing
Subclass `LLMService`, override `available()` -> True and `generate_day_plan` /
`plan_itinerary` to return canned dicts (including a fake place_id) to verify the
service's parsing, whitelist and fallback paths without a real model.
