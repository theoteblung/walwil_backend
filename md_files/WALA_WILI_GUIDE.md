# WALA WILI — Project Guide for Claude Code

**Read this file first before opening any code.** It tells you what the project
is, what problem it solves, every decision made so far, and which skill to load
for each type of task. After reading this, go directly to the skill listed for
your task — do not start browsing source files until you've read the relevant
skill.

---

## What is Wala Wili?

A **Python/Flask REST backend** that generates day-by-day travel itineraries.
The user inputs a destination, a set of interest sliders (25 categories), trip
parameters (people, days, hour range, transport modes, budget, hotel), and the
system returns a complete, geographically-logical itinerary rendered as editable
day cards with a per-day Google Map route.

The product has **two target audiences**:

1. **During development** — the owner tests via a simple browser page at `/`.
2. **For clients** — a mobile app calls the same REST API. The backend is
   provider-agnostic, so swapping from a free local model to Gemini or Claude
   is one line in `config.ini`.

The project is in **active development**. There is no production database yet —
the itinerary is generated fresh each time and editing is client-side only.

---

## The single most important design rule

> **The LLM never calls Google. Python feeds it pre-vetted places.**

Google Maps fetches the candidate places. Python scores, clusters, schedules, and
validates them. The LLM only selects, orders, and writes descriptions from the
pre-vetted list for each day. This means:
- A small local model (Qwen 14B on your MacBook M5) can produce usable results.
- If the LLM is unavailable or fails, a deterministic rules engine produces a
  complete itinerary labelled `provider_used: "fallback"`.
- The LLM physically cannot hallucinate a venue — any `place_id` it returns that
  wasn't in the candidate list is silently dropped.

Do not break this separation. Changes that make the LLM responsible for geography,
timing, or real-world data are wrong.

---

## Architecture in one paragraph

MVC + service layer. Controllers (`app/controllers/`) are thin — validate input,
call a service, return JSON. `ItineraryService` (`app/services/itinerary_service.py`)
orchestrates everything: it calls `GoogleMapsService` to fetch candidates, runs
the scoring/clustering/scheduling logic entirely in Python, then calls `LLMService`
to select and describe the pre-grouped stops per day. The browser test page
(`app/views/templates/index.html`) is vanilla HTML/CSS/JS, no build step.

---

## Key decisions made so far (and why)

**Interest sliders are a weight, not a filter.** A slider of 0.9 on "Sights &
Landmarks" makes those places score highest, but does not exclude others. Popular
places from Google backfill any day that would otherwise be sparse. The LLM (or
rules engine) then adds per-category diversity so one interest can't fill a whole
day.

**Geographic clustering before the LLM sees anything.** The backend runs k-means
on lat/lng to group candidates into per-day buckets before the LLM is called. This
prevents the "west Tokyo → east Tokyo → west Tokyo in one day" problem the project
was designed to avoid, even if the LLM gives poor output.

**Two planning modes (configurable).** `planning_mode = bucket` (default, safe):
Python clusters days, the LLM picks from each day's pre-grouped bucket of
candidates. `planning_mode = plan` (experimental): the LLM receives the whole
city pool (~40 scored places) and assigns them to days itself; Python then
validates (whitelist, dedupe, fill). Plan mode is used to test whether the local
Qwen model can do heavy planning. If it can't, bucket mode with a larger
`bucket_candidate_multiplier` is the fallback.

**Time-of-day awareness.** Each place category has a `CATEGORY_PERIOD` (1 morning
→ 4 evening) and a `PERIOD_EARLIEST_HOUR`. Nightlife is scheduled from 19:00,
museums in the morning. The hour range (`start_hour`/`end_hour`) controls day
length — a 09:00–21:00 window fills more stops including dinner.

**Transport per leg, not per trip.** The user picks a set of allowed modes
(walking, bicycling, train, bus, driving). Each leg gets a mode chosen by
distance. Hard realism override: a leg is never walking or cycling if it's longer
than 8km / 20km respectively, even if those are the only selected modes.

**LLM provider is swappable with one config line.** `provider = local` for free
testing (LM Studio or Apple MLX, OpenAI-compatible endpoint). `provider = gemini`
or `provider = claude` for client deployment. `local_model = auto` detects what
LM Studio has loaded. The Qwen3-14B thinking-model quirk (empty `content` field,
JSON buried in `reasoning_content`) is handled transparently in `_call_local`.

**Hotel as a real card.** The hotel is added as the first and last card in each
day's stop list (green "H" marker on the map). The user can drag it to the middle
for a midday rest, remove it, or add more hotel cards via a button. The map route
follows the card order, drawing each leg road-by-road (not as a straight line).

**Google Maps ToS boundary.** Only `place_id` is stored long-term. Names, hours,
ratings, coordinates beyond 30 days — never stored, always fetched live. The
owned editorial DB (not yet built) will hold: `place_id`, avg visit duration,
ticket price, editorial boost. Everything else comes from Google at generation time.

---

## Itinerary generation flow (step by step)

```
POST /api/itinerary/generate
  │
  ├─ 1. Geocode destination → viewport, country, anchor (hotel or center)
  ├─ 2. Pick wanted categories (sliders above threshold)
  ├─ 3. Google text search per category → candidate places tagged by category
  ├─ 4. Backfill: top attractions + restaurants → fill sparse days
  ├─ 5. Score every candidate: 0.55×slider + 0.30×rating + 0.15×popularity
  │
  ├─ [BUCKET MODE]
  │   ├─ Cluster candidates into N day-buckets by lat/lng (k-means)
  │   ├─ Fill thin days from nearest unused leftovers
  │   ├─ Stage-2 local search: move/swap stops between days to maximise
  │   │   (preference score − travel distance). Fixes spread-out days.
  │   └─ For each day: LLM picks from the bucket → _assign_schedule
  │
  ├─ [PLAN MODE]
  │   ├─ LLM receives entire pool (~40 places) + trip context
  │   ├─ LLM returns {days:[{day_number, title, stops:[place_id,...]}]}
  │   ├─ _validate_plan: whitelist, dedupe, fill empty days, optional repair
  │   └─ _assign_schedule per day (preserves LLM's selection + order)
  │
  └─ _assign_schedule (always):
      ├─ Select diverse stops (category cap) — or keep LLM's selection
      ├─ Order: nearest-neighbour then sort by CATEGORY_PERIOD — or keep LLM's
      ├─ Walk clock from start_hour: assign times, durations, skip if past end_hour
      └─ Per-leg transport by distance (+ hard override)
```

---

## File map (where things live)

```
wala_wili_backend/
├── run.py                              dev entrypoint
├── config.ini.example                  committed template; config.ini is gitignored
├── requirements.txt
├── Dockerfile / docker-compose.yml
├── MODELS.md                           local model guide (LM Studio / MLX)
├── DOCUMENTATION.md                    full per-function reference
├── run_local_model.sh                  shortcut launcher (qwen4, qwen14, …)
└── app/
    ├── __init__.py                     create_app(): CORS, blueprints, /health
    ├── config.py                       Config (reads config.ini + env overrides)
    ├── models/
    │   ├── travel_profile.py           25 CATEGORIES, TravelProfile, scheduling tables
    │   └── schemas.py                  GenerateItineraryRequest, POIStop, DayPlan,
    │                                   ItineraryResponse, ValidationError
    ├── services/
    │   ├── google_maps_service.py      GoogleMapsService (geocode, search, details, routes)
    │   ├── clustering.py               haversine_km, cluster_into_days, nearest_neighbour_order
    │   ├── llm_service.py              LLMService (local/gemini/claude, prompts, JSON parse)
    │   └── itinerary_service.py        ItineraryService.generate() — THE orchestrator
    ├── controllers/
    │   ├── itinerary_controller.py     GET /api/categories, POST /api/itinerary/generate
    │   └── places_controller.py        GET /api/places/{autocomplete,geocode,search,details}
    └── views/templates/
        └── index.html                  browser test page (vanilla JS, no build step)
```

---

## Skills — which to use for each task

These skills are attached. **Do not dig into source files until you have read
the skill for the relevant subsystem.** Each skill contains the exact details,
gotchas, and testing patterns for its area.

| Task type | Skill to read |
|---|---|
| Any task — orient first | `wala-wili-architecture` |
| Scoring, clustering, scheduling, transport, planning modes | `wala-wili-itinerary-engine` |
| LLM prompts, providers, local model, JSON parsing | `wala-wili-llm-providers` |
| Google Maps calls, place discovery, ToS, caching | `wala-wili-google-maps` |
| REST endpoints, request/response contract, validation | `wala-wili-rest-api` |
| Browser test page, cards, map, drag-and-drop | `wala-wili-frontend-tester` |
| Running, config, Docker, model switching, demo over WiFi | `wala-wili-run-ops` |

@.claude/skills/wala-wili-architecture/SKILL.md
@.claude/skills/wala-wili-itinerary-engine/SKILL.md
@.claude/skills/wala-wili-llm-providers/SKILL.md
@.claude/skills/wala-wili-google-maps/SKILL.md
@.claude/skills/wala-wili-rest-api/SKILL.md
@.claude/skills/wala-wili-frontend-tester/SKILL.md
@.claude/skills/wala-wili-run-ops/SKILL.md

---

## What is NOT done yet (known gaps to be aware of)

- **No persistence layer.** No database, no login, no saved itineraries. Editing
  is client-side only. The ERD exists (see DOCUMENTATION.md) but no SQLAlchemy
  models have been written.
- **No opening-hours grounding.** The scheduler doesn't check whether a venue is
  actually open at the planned time. This requires a trip start date (to know the
  weekday) and a `place_details` call per selected stop. Planned as the next
  upgrade to `_day_quality`.
- **No auth or rate limiting.** The API is open. Add before any public mobile
  launch.
- **Meal structure is not enforced.** The scheduler has no guaranteed lunch/dinner
  slot. If the day's candidate bucket has no food places, no meal is shown.
- **`plan` mode is experimental.** It works with cloud models but Qwen 14B is
  inconsistent. Test with `plan_repair = false` to see the model's raw ability,
  then enable it for production-quality output.
- **The editorial POI database doesn't exist yet.** The schema assumes you will
  build a `POIS` table with `place_id` (PK), `avg_visit_duration`,
  `ticket_price`, `editorial_boost`. Until then, durations come from the
  per-category defaults in `travel_profile.py` and prices are unknown.
