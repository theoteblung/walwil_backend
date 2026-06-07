# Wala Wili Backend — Project Guide (single source of truth)

A reference for the whole backend: architecture, every file/function, the
itinerary algorithm, scoring weights, the REST contract, and the LLM providers.
Read this instead of re-reading all the code.

---

## 1. What it does

Turns a destination + interest sliders + trip params into a day-by-day,
geographically logical itinerary, shown as editable cards with a per-day map.
LLM-assisted (local LM Studio / MLX by default; Gemini or Claude for clients),
with a deterministic rules engine as a fallback so it always returns something.

**Key principle:** the LLM never calls Google. The Python backend fetches all
places from Google, scores/clusters/schedules them, and the LLM only selects,
orders and describes from the pre-vetted candidates. This keeps results grounded
and lets even a small local model work.

---

## 2. Architecture (MVC + service layer)

```
Client (mobile / web test page)
   |  REST/JSON
   v
Controllers (app/controllers)         <- routes only
   v
ItineraryService (app/services)       <- orchestration ("the brain")
   |-- GoogleMapsService              <- geocode, places search, details
   |-- clustering.py                  <- geographic day grouping (pure Python)
   \-- LLMService                     <- local | gemini | claude  (+ fallback)
```

---

## 3. Files & responsibilities

### Entry / config
- run.py - dev entrypoint (python run.py); exposes app for gunicorn.
- app/__init__.py - create_app(): logging, CORS, blueprint registration,
  "/" test page (passes maps_key to template), /health, JSON error handlers.
- app/config.py - Config reads config.ini with env-var overrides (SECTION_KEY).
  Properties for Google key, LLM provider/keys/models, scoring weights,
  stops_per_day, server host/port/debug/log_level.
- config.ini.example - template (real config.ini is gitignored).

### Utils
- app/utils/logger.py - get_logger(name), colored leveled terminal logs.
  This is the "debug report"; every pipeline stage logs.

### Models (M)
- app/models/travel_profile.py
  - Category + CATEGORIES - the 25 interest categories (EN/ID labels + Google
    Places types + search terms + is_lodging).
  - TravelProfile - sliders{cat->0..1}, party_size, transport+transports[],
    budget, days, start_hour, end_hour, destination/hotel.
    wanted_categories(threshold) returns non-lodging cats above threshold.
  - Scheduling tables: DEFAULT_DURATION_MIN (per-category visit minutes),
    CATEGORY_PERIOD (1=morning..4=evening), PERIOD_EARLIEST_HOUR.
    Helpers duration_for(cat, curated), period_for(cat).
- app/models/schemas.py
  - GenerateItineraryRequest.from_json(body) - validate/parse request (sliders,
    days, transports[] or single transport, start_hour/end_hour, hotel).
  - POIStop - name, place_id, category_key, lat/lng, arrival_time,
    duration_minutes, description, rating, travel_mode, source.
  - DayPlan - day_number, title, summary, stops[].
  - ItineraryResponse - destination, days[], provider_used, hotel{}, debug.

### Services (business logic)
- app/services/google_maps_service.py - GoogleMapsService:
  - geocode(q) -> name, place_id, lat/lng, viewport, country (ISO code).
  - autocomplete(text, region) -> predictions, optionally country-filtered.
  - text_search(query, viewport, included_type, max) -> POIs w/ place_id,
    rating, userRatingCount, location (ranked without extra Details calls).
  - place_details(place_id) -> live hours/rating/location.
  - optimize_order(origin, stops, mode) -> Routes API waypoint optimization.
  - ToS: only place_id is persistable; everything else is fetched live.
- app/services/clustering.py - haversine_km, cluster_into_days(pois,k)
  (k-means on lat/lng), nearest_neighbour_order(pois, start).
- app/services/llm_service.py - LLMService:
  - available(), generate_day_plan(day, context, candidates) -> JSON dict.
  - _call_local (LM Studio/MLX, OpenAI-compatible; disables thinking with
    /no_think + enable_thinking:false, forces response_format:json_object,
    reads reasoning_content fallback), _resolve_local_model (auto queries
    /v1/models), _call_gemini, _call_claude.
- app/services/itinerary_service.py - ItineraryService.generate(req),
  the orchestrator. See section 4.

### Controllers (REST)
- app/controllers/itinerary_controller.py (/api)
  - GET  /api/categories         - the 25 categories for the slider UI.
  - POST /api/itinerary/generate - generate (422 user errors, 500 unexpected).
- app/controllers/places_controller.py (/api/places)
  - GET /autocomplete?q=&region= - location/hotel/add-place suggestions.
  - GET /geocode?q=              - resolve name -> coords + country.
  - GET /search?q=&near=         - POI text search.
  - GET /details?place_id=       - resolve a prediction to name + coords.

### View
- app/views/templates/index.html - test page: sliders, dest/hotel autocomplete
  (hotel filtered to destination country), hour-range selects, multi-select
  transport, generate button, editable + draggable day cards, per-day
  road-following map (starts/ends at hotel) + "Open in Google Maps" link,
  add-place autocomplete dropdown, debug panel.

---

## 4. The generation pipeline (ItineraryService.generate)

1. Geocode destination -> viewport; resolve anchor = hotel coords (or
   destination center) and hotel_info for the response.
2. Wanted categories = sliders >= threshold, top candidate_categories.
3. Discover candidates: text_search per wanted category (tagged w/ category).
4. Backfill (_discover_popular): top attractions + restaurants so days aren't
   sparse. Interests are a PRIORITY (weight), not a hard filter.
5. Score + sort every candidate (see section 5).
6. Cluster into `days` geographic buckets, fill thin days from nearest
   leftovers (per_day = _slots_for_window, derived from the hour range).
7. Stage-2 optimize (_optimize_assignment): local-search move/swap of stops
   between days to maximize sum of day-quality (preference - travel penalty).
   This is the Google Research "Optimizing LLM-based trip planning" method; it
   fixes awkward, spread-out days. _day_quality schedules a bucket and scores it.
8. Build each day: LLM (_day_from_llm) if available, else rules fallback
   (_day_fallback). Both call _assign_schedule.

### _assign_schedule (the per-day timing engine)
- Select n stops by score with per-category diversity (_select_diverse).
- Order: nearest-neighbour, then stable-sort by CATEGORY_PERIOD (morning->night,
  so nightlife lands in the evening, anchored by PERIOD_EARLIEST_HOUR).
- Walk the clock from start_hour; assign arrival_time, duration_minutes
  (duration_for); SKIP a stop that would run past end_hour (so a longer hour
  range = a fuller day, including dinner).
- Per-leg travel_mode via _transport_leg.

### _transport_leg (distance -> realistic mode)
From the user's allowed modes by leg distance: <=1.5 km walk, <=5 km bike, else
train/bus/driving. HARD realism override: a long leg is never walk/bike even if
those are the only modes picked (>8 km walk / >20 km bike -> driving).

---

## 5. Scoring & weights (why a place is chosen)

Per candidate:
    score = 0.55 * slider(category)     # user preference  (score_slider_weight)
          + 0.30 * (rating / 5)         # Google rating    (score_rating_weight)
          + 0.15 * popularity           # log(reviews)/log(100000), cap 1
          + editorial_boost             # optional curated nudge (default 0)
Then: per-category diversity cap per day -> time-of-day ordering -> Stage-2
day-assignment optimization. Backfill (popular) places carry a neutral category,
so they rank mostly on rating + popularity and only fill gaps.

---

## 6. REST contract (mobile)

POST /api/itinerary/generate
    {
      "destination": {"name":"Bali, Indonesia","place_id":"..."},
      "hotel": {"name":"...","place_id":"..."},
      "sliders": {"food_and_drink":0.9,"nature_and_parks":0.7},
      "party_size": 2,
      "transports": ["walking","train","bus"],
      "start_hour": 9, "end_hour": 21,
      "budget": "medium", "days": 3
    }
Response: { destination, day_count, provider_used, hotel{name,lat,lng}, days[
{day_number,title,summary,stops[{name,place_id,category_key,lat,lng,
arrival_time,duration_minutes,description,rating,travel_mode,source}]}], debug }.

---

## 7. LLM providers

config.ini [llm] provider = local | gemini | claude  (default local).
- local  - LM Studio or MLX, OpenAI-compatible at local_base_url
  (local_model=auto auto-detects). FREE testing. See MODELS.md.
- gemini / claude - cloud APIs for client deployment (just add a key).
- fallback - automatic if the chosen provider is unreachable: rules-based
  scheduling, fully functional, labeled provider_used:"fallback".

---

## 8. Run / deploy
- Local: pip install -r requirements.txt; cp config.ini.example config.ini
  (+ keys); python run.py -> http://localhost:8000.
- Docker: docker compose up --build.
- Maps in the test page need Maps JavaScript API + Directions API on the key
  (the "Open in Google Maps" link needs neither).

## 9. Known limitations / next steps
- No opening-hours grounding yet (needs a trip start date to know weekday hours);
  natural next upgrade to _day_quality.
- No persistence layer yet (see the ERD); itinerary editing is client-side only.
- Add auth + rate limiting before a public mobile launch.
