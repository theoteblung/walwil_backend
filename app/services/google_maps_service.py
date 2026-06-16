"""
app/services/google_maps_service.py
===================================
Thin wrapper over the Google Maps Platform REST APIs we use:

  * Geocoding API        -> resolve a typed city/place/hotel name to lat/lng + viewport
  * Places API (New)
      - Autocomplete     -> power the location search boxes in the UI
      - Text Search      -> discover candidate POIs by category within a viewport
      - Place Details    -> live opening hours / rating for selected stops
  * Routes API           -> optimize stop order within a day (TSP, up to 25 stops)

IMPORTANT (ToS): we never persist Google content except `place_id` (which is
allowed to be stored indefinitely). Everything else is fetched live.

Every method logs a debug report and raises GoogleMapsError on failure so the
caller can decide whether to fall back.
"""

import threading
from typing import Any, Dict, List, Optional

import requests

from app.config import config
from app.utils.logger import get_logger

# Thread-local store of every text_search call made during the current request.
# Endpoints that want a search audit call `begin_search_log()` at the start of
# the request and `consume_search_log()` to drain the entries. Thread-local so
# concurrent Flask requests don't trample each other's logs.
_search_log = threading.local()


def begin_search_log() -> None:
    _search_log.entries = []


def consume_search_log() -> List[Dict[str, Any]]:
    entries = getattr(_search_log, "entries", None) or []
    _search_log.entries = []
    return entries


def _append_search_log(entry: Dict[str, Any]) -> None:
    entries = getattr(_search_log, "entries", None)
    if entries is not None:
        entries.append(entry)

log = get_logger(__name__)

_GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
_AUTOCOMPLETE_URL = "https://places.googleapis.com/v1/places:autocomplete"
_TEXT_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
_DETAILS_URL = "https://places.googleapis.com/v1/places/{place_id}"
_ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"

_TIMEOUT = 15  # seconds


class GoogleMapsError(Exception):
    """Raised when a Google Maps Platform call fails."""


class GoogleMapsService:
    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key if api_key is not None else config.google_maps_key
        if not self.api_key or self.api_key.startswith("YOUR_"):
            log.warning("Google Maps API key is not set - map calls will fail until configured.")

    # ------------------------------------------------------------------ #
    # Geocoding
    # ------------------------------------------------------------------ #
    def geocode(self, query: str) -> Dict[str, Any]:
        """Resolve a free-text place name to coordinates + viewport bounds."""
        log.debug("geocode(query=%r)", query)
        try:
            resp = requests.get(
                _GEOCODE_URL,
                params={"address": query, "key": self.api_key},
                timeout=_TIMEOUT,
            )
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.error("geocode network error: %s", exc, exc_info=True)
            raise GoogleMapsError(str(exc)) from exc

        if data.get("status") != "OK" or not data.get("results"):
            log.error("geocode failed: status=%s", data.get("status"))
            raise GoogleMapsError(f"Geocode failed: {data.get('status')}")

        top = data["results"][0]
        loc = top["geometry"]["location"]
        viewport = top["geometry"].get("viewport", {})
        # Pull the ISO country code (e.g. "ID") for filtering hotel/place search.
        country = ""
        for comp in top.get("address_components", []):
            if "country" in comp.get("types", []):
                country = comp.get("short_name", "")
                break
        result = {
            "name": top.get("formatted_address", query),
            "place_id": top.get("place_id", ""),
            "lat": loc["lat"],
            "lng": loc["lng"],
            "viewport": viewport,
            "country": country,
        }
        log.info("geocoded %r -> (%.4f, %.4f) [%s]", query, result["lat"], result["lng"], country)
        return result

    # ------------------------------------------------------------------ #
    # Autocomplete (for the location + hotel search boxes)
    # ------------------------------------------------------------------ #
    def autocomplete(self, text: str, region: str = "") -> List[Dict[str, str]]:
        """
        Return place predictions for a partial query. If `region` (ISO country
        code, e.g. "ID") is given, results are restricted to that country - used
        so a hotel search for a Bali trip doesn't surface hotels in other countries.
        """
        log.debug("autocomplete(text=%r, region=%r)", text, region)
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
        }
        body: Dict[str, Any] = {"input": text}
        if region:
            body["includedRegionCodes"] = [region.lower()]
        try:
            resp = requests.post(
                _AUTOCOMPLETE_URL, headers=headers, json=body, timeout=_TIMEOUT
            )
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.error("autocomplete error: %s", exc, exc_info=True)
            raise GoogleMapsError(str(exc)) from exc

        out = []
        for s in data.get("suggestions", []):
            p = s.get("placePrediction")
            if p:
                out.append({
                    "place_id": p.get("placeId", ""),
                    "description": p.get("text", {}).get("text", ""),
                })
        log.info("autocomplete(%r) -> %d suggestions", text, len(out))
        return out

    # ------------------------------------------------------------------ #
    # Text Search (POI discovery by category)
    # ------------------------------------------------------------------ #
    def text_search(
        self,
        query: str,
        viewport: Dict[str, Any],
        included_type: Optional[str] = None,
        max_results: int = 10,
    ) -> List[Dict[str, Any]]:
        """
        Search POIs by text within a viewport. The response carries place_id,
        rating, userRatingCount and location, so candidates can be RANKED
        WITHOUT extra (billable) Details calls.
        """
        log.debug("text_search(query=%r, type=%s)", query, included_type)
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            # FieldMask controls billing - request only what we rank on.
            "X-Goog-FieldMask": ",".join([
                "places.id",
                "places.displayName",
                "places.location",
                "places.rating",
                "places.userRatingCount",
                "places.primaryType",
                "places.formattedAddress",
            ]),
        }
        body: Dict[str, Any] = {"textQuery": query, "maxResultCount": max_results}
        if included_type:
            body["includedType"] = included_type
        if viewport.get("northeast") and viewport.get("southwest"):
            body["locationBias"] = {
                "rectangle": {
                    "low": {
                        "latitude": viewport["southwest"]["lat"],
                        "longitude": viewport["southwest"]["lng"],
                    },
                    "high": {
                        "latitude": viewport["northeast"]["lat"],
                        "longitude": viewport["northeast"]["lng"],
                    },
                }
            }

        try:
            resp = requests.post(_TEXT_SEARCH_URL, headers=headers, json=body, timeout=_TIMEOUT)
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            log.error("text_search error: %s", exc, exc_info=True)
            raise GoogleMapsError(str(exc)) from exc

        if "error" in data:
            log.error("text_search API error: %s", data["error"].get("message"))
            raise GoogleMapsError(data["error"].get("message", "text_search failed"))

        out = []
        for p in data.get("places", []):
            loc = p.get("location", {})
            out.append({
                "place_id": p.get("id", ""),
                "name": p.get("displayName", {}).get("text", ""),
                "lat": loc.get("latitude"),
                "lng": loc.get("longitude"),
                "rating": p.get("rating", 0.0),
                "user_ratings": p.get("userRatingCount", 0),
                "primary_type": p.get("primaryType", ""),
                "address": p.get("formattedAddress", ""),
            })
        log.info("text_search(%r) -> %d places", query, len(out))
        _append_search_log({
            "query": query,
            "included_type": included_type,
            "max_results": max_results,
            "result_count": len(out),
            "result_names": [p["name"] for p in out],
        })
        return out

    # ------------------------------------------------------------------ #
    # Place Details (live hours/rating for selected stops only)
    # ------------------------------------------------------------------ #
    def place_details(self, place_id: str) -> Dict[str, Any]:
        log.debug("place_details(place_id=%s)", place_id)
        headers = {
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": "id,displayName,location,rating,regularOpeningHours,priceLevel",
        }
        try:
            resp = requests.get(_DETAILS_URL.format(place_id=place_id), headers=headers, timeout=_TIMEOUT)
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            log.error("place_details error: %s", exc, exc_info=True)
            raise GoogleMapsError(str(exc)) from exc

    # ------------------------------------------------------------------ #
    # Routes API - detect whether a drive between two cities requires a
    # ferry crossing (e.g. Surabaya -> Bali via Ketapang-Gilimanuk). We use
    # this to decide if the day-1 arrival cards should include a ferry leg.
    # ------------------------------------------------------------------ #
    def route_summary(
        self,
        origin: Dict[str, float],
        destination: Dict[str, float],
        travel_mode: str = "DRIVE",
    ) -> Dict[str, Any]:
        """
        Return {distance_km, duration_minutes, has_ferry} for a single route.
        On failure returns {has_ferry: False} so the caller never crashes.
        """
        log.debug("route_summary(%s -> %s, mode=%s)", origin, destination, travel_mode)
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": ",".join([
                "routes.duration",
                "routes.distanceMeters",
                "routes.legs.steps.travelMode",
                "routes.legs.steps.transitDetails",
                "routes.warnings",
            ]),
        }
        body = {
            "origin": {"location": {"latLng": {
                "latitude": origin["lat"], "longitude": origin["lng"]}}},
            "destination": {"location": {"latLng": {
                "latitude": destination["lat"], "longitude": destination["lng"]}}},
            "travelMode": travel_mode,
        }
        try:
            resp = requests.post(_ROUTES_URL, headers=headers, json=body, timeout=_TIMEOUT)
            data = resp.json()
            route = (data.get("routes") or [{}])[0]
            steps_have_ferry = False
            for leg in route.get("legs", []) or []:
                for step in leg.get("steps", []) or []:
                    if step.get("travelMode") == "FERRY":
                        steps_have_ferry = True
                        break
                if steps_have_ferry:
                    break
            warning_has_ferry = any(
                "ferr" in str(w).lower() for w in route.get("warnings", []) or []
            )
            dur = route.get("duration", "0s")
            try:
                duration_seconds = int(str(dur).rstrip("s"))
            except ValueError:
                duration_seconds = 0
            return {
                "distance_km": (route.get("distanceMeters", 0) or 0) / 1000.0,
                "duration_minutes": duration_seconds // 60,
                "has_ferry": bool(steps_have_ferry or warning_has_ferry),
            }
        except Exception as exc:  # noqa: BLE001
            log.warning("route_summary failed (%s); assuming no ferry", exc)
            return {"distance_km": 0.0, "duration_minutes": 0, "has_ferry": False}

    # ------------------------------------------------------------------ #
    # Routes API - optimize the order of a day's stops (TSP, <=25 waypoints)
    # ------------------------------------------------------------------ #
    def optimize_order(
        self, origin: Dict[str, float], stops: List[Dict[str, float]], travel_mode: str = "DRIVE"
    ) -> List[int]:
        """
        Return the optimized visiting order (indices into `stops`) using
        Routes API optimizeWaypointOrder. Falls back to original order on error.
        """
        if len(stops) < 2:
            return list(range(len(stops)))
        log.debug("optimize_order(%d stops, mode=%s)", len(stops), travel_mode)
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": "routes.optimizedIntermediateWaypointIndex",
        }
        body = {
            "origin": {"location": {"latLng": {"latitude": origin["lat"], "longitude": origin["lng"]}}},
            "destination": {"location": {"latLng": {"latitude": origin["lat"], "longitude": origin["lng"]}}},
            "intermediates": [
                {"location": {"latLng": {"latitude": s["lat"], "longitude": s["lng"]}}} for s in stops
            ],
            "travelMode": travel_mode,
            "optimizeWaypointOrder": True,
        }
        try:
            resp = requests.post(_ROUTES_URL, headers=headers, json=body, timeout=_TIMEOUT)
            data = resp.json()
            order = data["routes"][0]["optimizedIntermediateWaypointIndex"]
            log.info("optimize_order -> %s", order)
            return order
        except Exception as exc:  # noqa: BLE001
            log.warning("optimize_order failed (%s); keeping original order", exc)
            return list(range(len(stops)))
