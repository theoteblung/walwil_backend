---
name: wala-wili-rest-api
description: The Wala Wili REST API - the Flask controllers in app/controllers and the request/response schemas in app/models/schemas.py. Use this skill whenever adding or changing an HTTP endpoint, the JSON request/response contract the mobile app depends on, request validation, or error handling. Trigger it for "add an endpoint", "change the generate request/response", "the mobile dev needs field X", "validation rules", "what does /api/itinerary/generate return", or any work on the API surface.
---

# Wala Wili — REST API & Schemas

Flask blueprints in `app/controllers/`, DTOs in `app/models/schemas.py`. CORS is
enabled in `create_app()` so the mobile client can call from any origin.
Controllers are thin: validate -> call `ItineraryService` -> jsonify.

## Endpoints
`itinerary_controller.py` (prefix `/api`):
- `GET /api/categories` — the 25 categories `[{key,label_en,label_id,is_lodging}]`
  so clients render sliders without hardcoding.
- `POST /api/itinerary/generate` — main endpoint. 200 on success, 422 for
  user/validation errors, 500 (with terminal traceback) for unexpected ones.

`places_controller.py` (prefix `/api/places`):
- `GET /autocomplete?q=&region=` — location/hotel/add-place suggestions.
- `GET /geocode?q=` — name -> coords + country.
- `GET /search?q=&near=` — POI text search.
- `GET /details?place_id=` — resolve a prediction to name + coords (add-place).

Also `GET /health` and `GET /` (test page) in `app/__init__.py`.

## Request (POST /api/itinerary/generate)
```json
{
  "destination": {"name":"Bali, Indonesia","place_id":"..."},
  "hotel": {"name":"...","place_id":"..."},
  "sliders": {"food_and_drink":0.9,"nature_and_parks":0.7},
  "party_size": 2,
  "transports": ["walking","train","bus"],
  "start_hour": 9, "end_hour": 21,
  "budget": "medium", "days": 3
}
```
Parsed/validated by `GenerateItineraryRequest.from_json` (schemas.py):
- `destination.name` required; `sliders` required, keys must be valid category
  keys, values clamped 0..1.
- `days` 1..30. `transports` filtered to {driving,walking,bicycling,train,bus,
  transit}; single `transport` accepted for backward compat.
- `start_hour < end_hour`, both 0..24. Raises `ValidationError` (-> 422).

## Response
```json
{ "destination", "day_count", "provider_used", "hotel": {name,lat,lng},
  "days": [ {"day_number","title","summary",
    "stops": [ {"name","place_id","category_key","lat","lng","arrival_time",
                "duration_minutes","description","rating","travel_mode","source"} ]} ],
  "debug": {"stages":[...]} }
```
`provider_used` is `local|gemini|claude|fallback`. `source` is
`generated|user_added|hotel`. `debug.stages` traces the pipeline.

## DTOs (schemas.py)
`GenerateItineraryRequest`, `POIStop`, `DayPlan`, `ItineraryResponse`,
`ValidationError`. All are plain dataclasses with `to_dict()`; keep them
framework-free.

## When changing the contract
- Add fields to `POIStop`/`ItineraryResponse` and their `to_dict()`, and update
  the parsing in `from_json` if it's an input.
- Tell the mobile dev: update `DOCUMENTATION.md` section 6 (the contract) too.
- Validate via the Flask test client: `create_app().test_client().post(...)`.
