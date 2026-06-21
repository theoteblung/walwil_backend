# Wala Wili — Backend API Contract

This file is the **single source of truth** for what the mobile/web client
sends to the backend and what it gets back. Update this whenever an endpoint,
event, or response shape changes — the front-end can then be re-implemented
just by reading this doc.

Companion file: `md_files/MobileIntegrationExample.swift` (concrete Swift +
SwiftUI implementation of every contract below).

---

## Base URL

Configured per environment. Local dev defaults to `http://localhost:8000`.

---

## Endpoints

| Method | Path                                 | Purpose                                                                                  |
|--------|--------------------------------------|------------------------------------------------------------------------------------------|
| GET    | `/health`                            | Liveness check                                                                           |
| GET    | `/api/categories`                    | List the predetermined category taxonomy                                                 |
| GET    | `/api/places/autocomplete`           | Place suggestions for search boxes                                                       |
| GET    | `/api/places/details`                | Resolve a `place_id` to lat/lng                                                          |
| GET    | `/api/places/geocode`                | Resolve a free-text query to lat/lng + viewport + country                                |
| GET    | `/api/places/search`                 | POI search to add to an existing day                                                     |
| POST   | `/api/profile/generate`              | Lower-level: derive sliders + custom categories from purpose + places                    |
| POST   | `/api/itinerary/generate`            | Lower-level: build an itinerary from explicit sliders                                    |
| POST   | `/api/itinerary/plan`                | **Combined synchronous** — purpose+places → profile + search log + itinerary in one JSON |
| POST   | `/api/itinerary/plan/stream`         | **Combined streaming** — same input, Server-Sent Events with progressive per-day delivery and cancellation. **Recommended.** |

---

## `POST /api/itinerary/plan/stream` — request

`Content-Type: application/json`. The body is the same shape as `/api/itinerary/plan`.

```jsonc
{
  // multi-select chips from the wizard. Any language is OK — the LLM (or
  // deterministic fallback) translates them into sliders + custom categories.
  "purpose": ["Honeymoon", "Adventure"],
  "places":  ["Beaches", "Temples", "Waterfalls"],

  "destination": { "name": "Bali, Indonesia", "place_id": "ChIJ..." },
  "hotel":       { "name": "The Westin Nusa Dua, Bali", "place_id": "" },

  "party_size": 2,
  "days":       4,
  "transports": ["driving", "walking"],   // intra-trip movement modes
  "start_hour": 9,
  "end_hour":   21,
  "budget":     "medium",                 // "low" | "medium" | "high"

  // optional arrival/return logistics
  "arrival": { "mode": "flight", "from": { "name": "Surabaya, East Java", "place_id": "" } },
  "return":  { "mode": "flight", "to":   { "name": "Surabaya, East Java", "place_id": "" } }
  // mode: "flight" | "driving" | "train" | "bus" | "ferry"
}
```

LLM on/off is a **server-side** setting (`[llm] use_for_profile` and
`use_for_itinerary` in `config.ini`). Clients don't pass it.

---

## `POST /api/itinerary/plan/stream` — response

`Content-Type: text/event-stream`. The connection stays open from request
through the last event. A SSE comment `: heartbeat\n\n` is emitted every
10 s of idle to keep proxies / mobile carrier NATs from killing the socket.

### Event sequence (typical successful run, 3-day trip)

```
event: hello
data: {"ok": true}

event: stage
data: {"stage": "profile_started", "purposes": [...], "places": [...], "destination": "Bali", "use_llm": true}

event: stage
data: {"stage": "profile_ready", "sliders": {...}, "custom_categories": [...], "used_llm": true}

event: profile
data: { ...full Profile (see below) }

event: stage
data: {"stage": "geocode", ...}

event: stage
data: {"stage": "categories", ...}

event: stage
data: {"stage": "discovery", ...}

event: stage
data: {"stage": "accessibility_filter", "kept": 28, "dropped": 4, ...}

event: stage
data: {"stage": "clustering", "buckets": [4, 5, 4]}

event: stage
data: {"stage": "arrival", "mode": "flight", "starts": "07:30", "cards": [...]}

event: stage
data: {"stage": "day_1_ready", "day_number": 1, "stop_count": 7}

event: day
data: { ...DayPlan #1 (with arrival cards already attached) }

event: stage
data: {"stage": "day_2_ready", "day_number": 2, "stop_count": 5}

event: day
data: { ...DayPlan #2 }

event: stage
data: {"stage": "day_3_ready", "day_number": 3, "stop_count": 6}

event: day
data: { ...DayPlan #3 (with return cards already attached) }

event: stage
data: {"stage": "done", "day_count": 3, "provider": "local"}

event: result
data: { ...PlanResult — see below }
```

### `event: day` payload — a single `DayPlan`

Emit-as-soon-as-built. The client should **append immediately**; do not wait
for `event: result`. Arrival cards are already prepended to day 1; return
cards are already appended to the last day.

```jsonc
{
  "day_number": 1,
  "title":      "Arrival day",
  "summary":    "Travel from Surabaya to Bali, Indonesia, then settle in.",
  "stops": [
    {
      "name":              "Depart Surabaya - Juanda International Airport",
      "place_id":          "ChIJ...",
      "category_key":      "transportation",
      "lat":               -7.3797,
      "lng":               112.7867,
      "arrival_time":      "07:30",
      "duration_minutes":  150,
      "description":       "Check in for your flight to Bali.",
      "rating":            0.0,
      "travel_mode":       "flight",        // walking | driving | bicycling | train | bus | transit | flight | ferry
      "travel_minutes":    0,               // estimated minutes FROM previous stop
      "source":            "arrival"        // "generated" | "user_added" | "arrival" | "return" | "hotel"
    },
    /* ... more stops ... */
  ]
}
```

### `event: profile` payload

```jsonc
{
  "purposes":          ["Honeymoon", "Adventure"],
  "places":            ["Beaches", "Temples"],
  "sliders":           { "outdoor_activities": 0.95, "spa_and_wellness": 0.85 },
  "custom_categories": [
    { "key": "temples", "label_en": "Temples",
      "search_terms": ["temple","shrine","place of worship"],
      "places_types": ["hindu_temple","place_of_worship"],
      "confidence":   0.85 }
  ],
  "used_llm": true     // false when [llm] use_for_profile=false or no provider reachable
}
```

### `event: result` payload — end-of-stream summary

The days have already arrived via `day` events; they are **not** repeated here.

```jsonc
{
  "profile":        { /* same shape as `event: profile` */ },
  "search_queries": [
    { "query": "beach in Bali", "included_type": "beach",
      "max_results": 10, "result_count": 8,
      "result_names": ["Nusa Dua Beach", "..."] }
  ],
  "flags": {
    "use_llm_profile":   true,
    "use_llm_itinerary": false
  },
  "itinerary_meta": {
    "destination":   "Bali, Indonesia",
    "day_count":     3,
    "provider_used": "local",        // "local" | "gemini" | "claude" | "fallback"
    "hotel":         { "name": "Westin Nusa Dua", "lat": -8.79, "lng": 115.23, "place_id": "..." }
  }
}
```

### `event: cancelled`

Emitted by the server when the client disconnects mid-stream (browser
AbortController, mobile `URLSessionTask.cancel()`, OkHttp `eventSource.cancel()`).

```jsonc
{ "reason": "Cancelled before day 3" }
```

Days that already arrived stay valid on the client. The client should keep
them rendered and surface a "Cancelled" badge.

### `event: error`

```jsonc
{ "error": "destination.name is required.", "status": 422 }
```

`status` is the HTTP-style code the synchronous endpoint would have returned
(422 for validation, 500 for unexpected). The SSE response itself is always
200 once the stream opens.

### `: heartbeat`

```
: heartbeat
```

SSE comment lines start with `:`. Ignore them. The server emits one every
10 s of inactivity so the socket stays warm.

---

## Cancellation

Clients cancel by closing the HTTP request. The backend detects this via
`GeneratorExit` on the SSE response generator, sets an internal
`threading.Event`, and the worker thread checks it between days. The worker
raises `CancelledError` cleanly, which becomes `event: cancelled` on the
wire.

| Client                | How to cancel                                 |
|-----------------------|-----------------------------------------------|
| Browser `fetch`       | `controller.abort()` on the AbortController    |
| iOS `URLSession`      | `dataTask.cancel()`                            |
| Android OkHttp        | `eventSource.cancel()`                         |
| Plain HTTP / raw sock | Close the connection                           |

---

## `POST /api/itinerary/plan` — synchronous variant

Same body, same response shape as the streaming endpoint **except** the
itinerary fields are returned together in one JSON. Use this if you don't
need progressive UI (server-to-server, batch tools, etc.). Blocks for the
full generation duration (~10-60 s); plain HTTP clients can time out.

```jsonc
{
  "profile":        { ... },
  "search_queries": [ ... ],
  "flags":          { ... },
  "itinerary": {
    "destination":   "...",
    "day_count":     3,
    "provider_used": "...",
    "hotel":         { ... },
    "days":          [ /* full DayPlan list */ ],
    "debug":         { "stages": [...] }
  }
}
```

---

## `POST /api/profile/generate` — request

```jsonc
{
  "purpose":     ["Honeymoon", "Adventure"],  // or a single string for legacy
  "places":      ["Beaches", "Temples"],
  "destination": "Bali"                        // optional, helps the LLM
}
```

## `POST /api/profile/generate` — response

Same shape as the `event: profile` payload but without `purposes/places/used_llm`:

```jsonc
{
  "sliders":           { "spa_and_wellness": 0.85, ... },
  "custom_categories": [ { "key": "temples", ... } ]
}
```

---

## `GET /api/places/autocomplete?q=...&region=ID`

```jsonc
{ "suggestions": [
    { "place_id": "ChIJ...", "description": "Bali, Indonesia" },
    { "place_id": "ChIJ...", "description": "Bali Barat National Park" }
]}
```

`region` is an optional ISO 3166-1 alpha-2 country code to bias results.

---

## `GET /api/places/details?place_id=ChIJ...`

```jsonc
{ "place_id": "ChIJ...", "name": "Westin Nusa Dua",
  "lat": -8.79, "lng": 115.23, "rating": 4.6 }
```

---

## `GET /api/places/geocode?q=Bali%2C+Indonesia`

```jsonc
{ "name": "Bali, Indonesia", "place_id": "ChIJ...",
  "lat": -8.41, "lng": 115.19,
  "viewport": { "northeast": {"lat":..., "lng":...},
                "southwest": {"lat":..., "lng":...} },
  "country": "ID" }
```

---

## Backend stage names (used in `event: stage` and the `debug.stages` list)

| Stage                 | Meaning                                                                |
|-----------------------|------------------------------------------------------------------------|
| `profile_started`     | LLM (or fallback) is about to analyse purpose + places                 |
| `profile_ready`       | Profile derived; sliders + custom categories ready                     |
| `geocode`             | Destination + hotel resolved to lat/lng                                |
| `categories`          | Slider categories selected for Google Maps search                      |
| `discovery`           | Per-category text search complete                                      |
| `backfill`            | Topped up with popular places when category results were thin          |
| `accessibility_filter`| Dropped ferry-only / too-far candidates                                |
| `clustering`          | k-means + leftover-fill + stage-2 local search produced day buckets    |
| `route_enrichment`    | Long-drive days got corridor POIs (restaurants + attractions)          |
| `arrival`             | Day-1 arrival cards built (e.g. depart-Surabaya → arrive-Bali → hotel) |
| `day_N_ready`         | DayPlan N finished — `event: day` follows                              |
| `return`              | Last-day return cards built (e.g. check-out → flight home)             |
| `done`                | Whole pipeline finished                                                |

---

## Server-side config knobs (read-only from the client's POV)

In `config.ini`:

| Section      | Key                       | Default | Effect                                                                                       |
|--------------|---------------------------|---------|----------------------------------------------------------------------------------------------|
| `[llm]`      | `provider`                | local   | `local` (LM Studio / MLX), `gemini`, or `claude`                                            |
| `[llm]`      | `use_for_profile`         | true    | When false the profile is derived via the deterministic mapping                              |
| `[llm]`      | `use_for_itinerary`       | true    | When false every day's plan is built by the rules-based scheduler                            |
| `[itinerary]`| `max_day_radius_km`       | 5.0     | Cluster-tightness; same value used by LLM and fallback paths                                 |
| `[itinerary]`| `mainland_link_km`        | 18.0    | Auto-keep distance for accessibility filter                                                  |
| `[itinerary]`| `accessibility_far_km`    | 80.0    | Hard drop distance                                                                           |
| `[itinerary]`| `route_enrich_trigger_km` | 30.0    | When a day's centroid sits this far from the anchor, corridor POIs are added                 |
| `[itinerary]`| `hotel_checkin_hour`      | 14      | Earliest hour the hotel check-in card lands on day 1                                         |
| `[itinerary]`| `hotel_checkout_hour`     | 11      | Latest hour the hotel check-out card lands on the last day                                   |
| `[itinerary]`| `lunch_hour`              | 12      | Anchor minute-of-day for lunch (lands at lunch_hour:30 by default)                           |
| `[itinerary]`| `dinner_hour`             | 18      | Anchor minute-of-day for dinner                                                              |

---

## Change log (most recent at top)

- **2026-06-21** — `/api/itinerary/plan/stream` now emits one `event: day`
  per finished day (progressive UI), plus a new `event: cancelled` when the
  client disconnects mid-stream. `event: result` no longer ships the days
  array; clients combine `itinerary_meta` with the accumulated `day` events.
- **2026-06-20** — LLM on/off moved from request body to `[llm]
  use_for_profile` / `use_for_itinerary` in `config.ini`.
- **2026-06-14** — Streaming SSE endpoint introduced (`/api/itinerary/plan/stream`).
- **2026-06-14** — Single combined endpoint `/api/itinerary/plan` introduced
  (was: separate `/profile/generate` then `/itinerary/generate`).
