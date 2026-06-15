---
name: wala-wili-frontend-tester
description: The Wala Wili browser test page in app/views/templates/index.html - sliders, destination/hotel autocomplete, hour-range + multi-transport inputs, the editable & draggable day cards, the per-day Google map (road-following, hotel-anchored) and the "Open in Google Maps" fallback link, plus the add-place dropdown and hotel bookend cards. Use this skill for any change to the test UI: card behaviour, drag-and-drop, map rendering, hotel cards, autocomplete, or how the page builds the request and renders the response. Trigger it for "the map shows straight lines", "add a UI control", "reorder cards", "hotel card", "map not loading", or any front-end tweak.
---

# Wala Wili — Frontend Test Page

Single file: `app/views/templates/index.html` (HTML + CSS + vanilla JS, no build
step). It's a deliberately simple tester, not production UI. Served at `/` with
the Google Maps key injected via Jinja `{{ maps_key }}`.

## Layout
- Left panel: destination + hotel autocomplete, people/days, start/end hour
  selects, budget, multi-select transport checkboxes (walking/driving/bicycling/
  train/bus), interest sliders (built from `GET /api/categories`), Generate button.
- Right: day cards + a debug panel showing `response.debug`.

## Key JS pieces
- `wireAutocomplete(inputId, sugId, onPick, getRegion)` — generic suggestions
  dropdown hitting `/api/places/autocomplete`. Hotel + add-place pass
  `getRegion=()=>destCountry` so results are filtered to the destination country.
  `fetchDestCountry()` resolves the country after a destination is picked.
- `generate()` — collects inputs (incl. `transports[]`, `start_hour`, `end_hour`)
  and POSTs to `/api/itinerary/generate`.
- `addHotelBookends(data)` — runs ONCE on receive; inserts a hotel "stop" card at
  the start and end of each day (source `"hotel"`). The user can drag it into the
  middle, remove it, or add more via the "+ add hotel stop" button. Not re-run on
  every render, so deletions stick.
- `renderItinerary(data)` — builds day cards, calls `recomputeTimes(day)` and
  `drawDayMap(day, di)`.
- `stopEl(day, s, di, si)` — one card. Editable name/desc (contenteditable),
  up/down buttons (`moveStop`), HTML5 drag-to-reorder (`dragCtx`), remove. Hotel
  cards (`source==="hotel"`) get green styling and a "Hotel" tag.
- `recomputeTimes(day)` — re-sequences arrival times from `start_hour` using each
  stop's `duration_minutes` (hotel stops are 0 min; uses `Number.isFinite` so 0
  isn't treated as 60).
- Add-place box — its own autocomplete dropdown; on pick calls
  `/api/places/details` to get coords, then pushes a `source:"user_added"` stop.

## Map (`drawDayMap`)
- Renders markers + a route that FOLLOWS ROADS by drawing each leg individually
  (`drawLeg`): tries the leg's mode, then DRIVING, then a straight `drawPolyline`
  — important because transit often isn't routable (e.g. Bali) and a single
  transit waypoint route returns straight lines.
- Hotel stops -> green "H" marker; other stops -> sequential numbers. Route follows
  the card order (hotel bookends are first/last in `day.stops`).
- `gmapsDirUrl(day)` builds an `https://www.google.com/maps/dir/?api=1...` link
  ("Open this day's route in Google Maps") — works with NO API key/APIs, the
  zero-setup fallback when the embedded map can't load.
- `legMode`/`gmodeFor` map our modes (train/bus -> TRANSIT, etc.) to Google modes.

## Gotchas
- Embedded map needs **Maps JavaScript API + Directions API** enabled on the key;
  the "Open in Google Maps" link needs neither.
- Never use localStorage/sessionStorage — keep state in JS variables.
- After editing, syntax-check the main inline script (extract it and
  `node --check`) before shipping.
