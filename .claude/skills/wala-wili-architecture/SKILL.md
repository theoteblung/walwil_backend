---
name: wala-wili-architecture
description: Project map and orientation for the Wala Wili travel-itinerary backend (Python/Flask). Use this skill FIRST whenever working anywhere in the wala_wili_backend repo - to understand the folder layout, the MVC + service-layer architecture, the request-to-itinerary data flow, where each piece of logic lives, and the core design principle (the LLM never calls Google; Python feeds it pre-vetted places). Trigger it for any task that touches this project, even small ones, before editing files, so changes land in the right layer.
---

# Wala Wili Backend — Architecture & Orientation

A Python/Flask REST backend that turns a destination + interest sliders + trip
params into a day-by-day, geographically logical itinerary, shown as editable
cards with a per-day map. LLM-assisted (local LM Studio / MLX by default; Gemini
or Claude for clients), with a deterministic rules engine as a fallback.

## Core design principle (do not break this)
The **LLM never calls Google**. Python fetches all places from Google, scores /
clusters / schedules them, and the LLM only selects, orders and describes from
the pre-vetted candidates. Python owns *geography, feasibility, timing*; the LLM
owns *judgment and language*. This keeps results grounded and lets a small local
model work, and the rules fallback always returns something.

## Architecture (MVC + service layer)
```
Client (mobile / web test page)  --REST/JSON-->
Controllers (app/controllers)         routes only, validation
   -> ItineraryService (app/services) orchestration ("the brain")
        |- GoogleMapsService           geocode, places search, details, routes
        |- clustering.py               geographic day grouping (pure Python)
        \- LLMService                  local | gemini | claude  (+ fallback)
```

## File map (what lives where)
- `run.py` — dev entrypoint (`python run.py`); gunicorn imports `run:app`.
- `app/__init__.py` — `create_app()`: logging, CORS, blueprints, `/` test page
  (passes `maps_key`), `/health`, JSON error handlers.
- `app/config.py` — `Config` reads `config.ini` + env overrides (`SECTION_KEY`).
- `app/utils/logger.py` — `get_logger(name)`; colored terminal "debug report".
- `app/models/travel_profile.py` — the 25 `CATEGORIES`, `TravelProfile`, and
  scheduling tables (`DEFAULT_DURATION_MIN`, `CATEGORY_PERIOD`,
  `PERIOD_EARLIEST_HOUR`, `duration_for`, `period_for`).
- `app/models/schemas.py` — `GenerateItineraryRequest`, `POIStop`, `DayPlan`,
  `ItineraryResponse`, `ValidationError`.
- `app/services/google_maps_service.py` — `GoogleMapsService` (Google calls).
- `app/services/clustering.py` — `haversine_km`, `cluster_into_days`,
  `nearest_neighbour_order`.
- `app/services/llm_service.py` — `LLMService` (providers + prompts).
- `app/services/itinerary_service.py` — `ItineraryService.generate()` (the
  orchestrator and all the planning logic).
- `app/controllers/itinerary_controller.py` — `/api/categories`,
  `/api/itinerary/generate`.
- `app/controllers/places_controller.py` — `/api/places/{autocomplete,geocode,
  search,details}`.
- `app/views/templates/index.html` — the browser test page.
- Root: `config.ini.example`, `requirements.txt`, `Dockerfile`,
  `docker-compose.yml`, `MODELS.md`, `DOCUMENTATION.md`, `run_local_model.sh`.

`DOCUMENTATION.md` in the repo is the long-form version of this map; read it for
full per-function detail.

## Request -> itinerary flow (high level)
1. Geocode destination; resolve hotel anchor.
2. Pick wanted categories from sliders above threshold.
3. Discover candidates from Google per category + backfill popular places.
4. Score every candidate (preference-weighted) and sort.
5. Either **bucket mode** (cluster days, LLM picks per bucket) or **plan mode**
   (LLM assigns the whole pool, Python validates). Controlled by
   `[itinerary] planning_mode`.
6. Schedule each day within the hour window (time-of-day order, durations,
   per-leg transport); LLM writes titles/descriptions, or the rules fallback does.

## Which skill to reach for next
- Itinerary algorithm / scoring / scheduling / planning modes -> **wala-wili-itinerary-engine**
- LLM providers, local model, prompts -> **wala-wili-llm-providers**
- Google Maps calls / ToS -> **wala-wili-google-maps**
- REST endpoints / mobile contract -> **wala-wili-rest-api**
- The HTML test page / map / cards -> **wala-wili-frontend-tester**
- Running, config, Docker, model switching -> **wala-wili-run-ops**

## House rules
- Keep the LLM out of Google calls and out of hard geography/timing.
- Anything user-facing or contract-changing also needs the matching tests run
  (`python -c` smoke tests against mocked services are the norm in this repo).
- After editing, list which files changed so they can be synced.
