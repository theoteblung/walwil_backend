---
name: wala-wili-google-maps
description: The Wala Wili Google Maps Platform integration in app/services/google_maps_service.py - geocoding, Places API (New) text search + autocomplete + details, and Routes API waypoint optimization. Use this skill whenever calling Google, adding/changing a Maps feature, debugging place discovery, working with place_id, country/region filtering, field masks/billing, or the caching Terms-of-Service rules. Trigger it for "search isn't returning places", "filter hotels to the destination country", "get opening hours", "optimize the route order", "what can we cache", or any work involving Google Maps data.
---

# Wala Wili — Google Maps Integration

`app/services/google_maps_service.py`. `GoogleMapsService` wraps the Google Maps
Platform REST APIs. Raises `GoogleMapsError` on failure so callers can fall back.
APIs used: Geocoding, Places API (New), Routes. The key lives in
`config.google_maps_key`.

## Methods
- `geocode(q)` -> `{name, place_id, lat, lng, viewport, country}`. `country` is
  the ISO code parsed from `address_components`, used to filter hotel/place search.
- `autocomplete(text, region="")` -> predictions `[{place_id, description}]`.
  `region` (ISO country code) adds `includedRegionCodes` so e.g. a Bali hotel
  search doesn't surface other countries.
- `text_search(query, viewport, included_type, max_results)` -> POIs with
  `place_id, name, lat, lng, rating, user_ratings, primary_type, address`. The
  response carries rating + review count, so candidates are RANKED WITHOUT extra
  Details calls. `locationBias` is set from the viewport rectangle.
- `place_details(place_id)` -> live `displayName, location, rating,
  regularOpeningHours, priceLevel` (used for the add-place dropdown and any
  future opening-hours grounding).
- `optimize_order(origin, stops, travel_mode="DRIVE")` -> Routes API
  `optimizeWaypointOrder` (TSP, <=25 waypoints); returns optimized index order,
  falls back to original order on error.

## Field masks & billing
Places (New) bills by the `X-Goog-FieldMask` header — request only the fields
you rank on. text_search uses a lean mask (id, displayName, location, rating,
userRatingCount, primaryType, formattedAddress). Don't widen it casually.

## CRITICAL: caching / Terms of Service
- You MAY store `place_id` indefinitely. It is the only persistable Google field.
- You may cache lat/lng up to ~30 days.
- You must NOT pre-fetch/store names, hours, ratings, photos beyond the allowed
  exceptions. Everything else is fetched live at generation time.
- Therefore the project never builds an offline copy of Google's POI data; the
  owned DB (see the ERD) stores only `place_id` + your own editorial fields
  (ticket price, avg visit duration, editorial boost).

## How discovery uses these
`ItineraryService._discover_candidates` builds queries from the category tables
in `travel_profile.py`: `f"{category.search_terms[0]} in {destination}"` with
`includedType = category.places_types[0]`. `_discover_popular` adds fixed queries
("top tourist attractions", "things to do", "best restaurants"). The keywords are
hardcoded per category on purpose (valid Google enum types, deterministic, free)
— not LLM-generated.

## Endpoints that surface these
`places_controller.py`: `/api/places/autocomplete?q=&region=`, `/geocode?q=`,
`/search?q=&near=`, `/details?place_id=`. See wala-wili-rest-api.

## Debugging
Every method logs at DEBUG/INFO. If a call fails, check the `x-deny-reason`
network header and that the key has the right APIs enabled (Geocoding, Places
API New, Routes; the test-page map also needs Maps JavaScript + Directions).
