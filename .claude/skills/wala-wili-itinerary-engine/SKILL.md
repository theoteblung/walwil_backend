---
name: wala-wili-itinerary-engine
description: The Wala Wili itinerary generation algorithm in app/services/itinerary_service.py. Use this skill whenever changing HOW the itinerary is built - candidate scoring and weights, geographic clustering into days, per-day scheduling (time-of-day order, durations, hour window), transport selection by distance, the bucket-vs-plan planning modes, the Stage-2 local-search optimizer, day filling/backfill, or the LLM-vs-fallback day builders. Trigger it for requests like "places are spread across the city", "nightclub showing at noon", "add lunch/dinner", "days are too short/long", "make the LLM do the planning", "tune the scoring", or any change to which places appear and in what order.
---

# Wala Wili — Itinerary Engine

All of this lives in `app/services/itinerary_service.py` (orchestration) with
scheduling tables in `app/models/travel_profile.py`. The LLM only selects/orders/
describes from pre-vetted places; Python owns geography, feasibility and timing.

## Pipeline (ItineraryService.generate)
1. `maps.geocode()` + `_resolve_anchor()` -> destination viewport + hotel anchor
   (and `hotel_info` for the response).
2. `wanted_categories(threshold)` -> sliders above `slider_threshold`, top
   `candidate_categories`.
3. `_discover_candidates()` (Google text search per category) +
   `_discover_popular()` (top attractions/restaurants) so days aren't sparse.
   **Interests are a weight, not a hard filter.**
4. `_score()` every candidate, sort desc.
5. Branch on `config.planning_mode`:
   - `_generate_bucket_mode()` — cluster + fill + optimize, LLM picks per day.
   - `_generate_plan_mode()` — LLM assigns the whole pool, `_validate_plan()`.
6. Build days; `_assign_schedule()` times each day.

## Scoring & weights (`_score`)
```
score = 0.55*slider(category) + 0.30*(rating/5) + 0.15*popularity + editorial_boost
popularity = log(userRatingCount+1)/log(100000), capped at 1
```
- `slider` (preference) is the heaviest term — the priority signal.
- `popularity` is review COUNT, not review text (no sentiment analysis anywhere).
- Weights are config-driven: `score_slider_weight`, `score_rating_weight`,
  `score_popularity_weight`.

## Day grouping (clustering.py)
- `cluster_into_days(pois, k=days)` — k-means on lat/lng; prevents cross-city days.
- `_fill_days()` — top up thin days from nearest unused leftovers.
- `_optimize_assignment()` — Stage-2 local search (Google Research method):
  move/swap stops between days while it raises `_day_quality` (preference minus
  intra-day travel). This fixes awkward, spread-out days. Has a guarded
  swap loop (membership checks + break on success) — keep that intact.

## Scheduling (`_assign_schedule(places, anchor, profile, reselect, reorder)`)
- `reselect=True` -> `_select_diverse(n)`: top-n by score with a per-category cap
  so one interest can't fill a day. `reselect=False` keeps all given places (plan
  mode, LLM already chose).
- `reorder=True` -> nearest-neighbour then stable sort by `CATEGORY_PERIOD`
  (1 morning .. 4 evening), anchored by `PERIOD_EARLIEST_HOUR` (evening>=19:00),
  so a nightclub lands at night. `reorder=False` keeps LLM order.
- Walks the clock from `start_hour`; assigns `arrival_time`, `duration_minutes`
  via `duration_for(category, curated)`; **skips** a stop that would run past
  `end_hour`. So a longer hour window = a fuller day (incl. dinner).
- `n` per day = `_slots_for_window` = `max(stops_per_day, window_hours/2)`.

## Transport (`_transport_leg(allowed, frm, to)`)
By leg distance from the user's selected modes: <=1.5km walk, <=5km bike, else
train/bus/driving. **Hard realism override**: a long leg is never walk/bike even
if only those were picked (>8km walk / >20km bike -> driving).

## Planning modes
- **bucket** (default, safe): `bucket_candidate_multiplier` feeds the LLM more
  candidates than slots (~12 for a 6-slot day). Days pre-grouped, so the model
  can't break geography.
- **plan**: LLM gets the whole `pool_size` (default 40); `_validate_plan()`
  enforces place_id whitelist (drops hallucinations), dedupe across days, fills
  empty days, owns timing. `plan_repair=true` runs the Stage-2 optimizer after;
  `false` shows the model's raw planning. Auto-falls back to bucket if no LLM.

## Common changes & where
- "Nightclub at noon" -> `CATEGORY_PERIOD` / `PERIOD_EARLIEST_HOUR`.
- "Need lunch AND dinner" -> guarantee 2 food candidates in `_fill_days` and give
  a dinner a late period; not currently enforced (known gap).
- "Day too packed/short" -> `_slots_for_window`, `stops_per_day`, hour range.
- "Tune what gets picked" -> weights in `_score` (config), or `_select_diverse` cap.
- "LLM should plan more" -> `planning_mode=plan` (see wala-wili-llm-providers).

## Testing pattern
Smoke-test with a mocked `GoogleMapsService` (subclass returning fake
`text_search` results with lat/lng/rating/user_ratings) and a mocked or absent
`LLMService`, then assert day counts, stop order, times, and `travel_mode`.
Always grep out INFO/DEBUG/STAGE log lines when printing test output.
