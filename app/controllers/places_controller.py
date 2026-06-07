"""
app/controllers/places_controller.py
=====================================
REST endpoints backing the location search boxes (destination + hotel) and the
"add/edit places from Google Maps research" feature.

Routes (all JSON):
  GET /api/places/autocomplete?q=...   -> place predictions for the search boxes
  GET /api/places/search?q=...&near=...-> POIs the user can add to a day
  GET /api/places/geocode?q=...        -> resolve a name to coordinates
"""

from flask import Blueprint, jsonify, request

from app.services.google_maps_service import GoogleMapsService, GoogleMapsError
from app.utils.logger import get_logger

log = get_logger(__name__)

places_bp = Blueprint("places", __name__, url_prefix="/api/places")
_maps = GoogleMapsService()


@places_bp.get("/autocomplete")
def autocomplete():
    q = (request.args.get("q") or "").strip()
    region = (request.args.get("region") or "").strip()
    if len(q) < 2:
        return jsonify({"suggestions": []})
    try:
        return jsonify({"suggestions": _maps.autocomplete(q, region=region)})
    except GoogleMapsError as exc:
        log.error("autocomplete endpoint failed: %s", exc)
        return jsonify({"error": str(exc)}), 502


@places_bp.get("/details")
def details():
    """Resolve a place_id to name + coordinates (for the add-place dropdown)."""
    pid = (request.args.get("place_id") or "").strip()
    if not pid:
        return jsonify({"error": "place_id is required"}), 400
    try:
        d = _maps.place_details(pid)
        loc = d.get("location", {})
        return jsonify({
            "place_id": pid,
            "name": d.get("displayName", {}).get("text", ""),
            "lat": loc.get("latitude"),
            "lng": loc.get("longitude"),
            "rating": d.get("rating", 0.0),
        })
    except GoogleMapsError as exc:
        log.error("details endpoint failed: %s", exc)
        return jsonify({"error": str(exc)}), 502


@places_bp.get("/geocode")
def geocode():
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"error": "q is required"}), 400
    try:
        return jsonify(_maps.geocode(q))
    except GoogleMapsError as exc:
        log.error("geocode endpoint failed: %s", exc)
        return jsonify({"error": str(exc)}), 502


@places_bp.get("/search")
def search():
    """Search POIs to add/edit into an itinerary day."""
    q = (request.args.get("q") or "").strip()
    near = (request.args.get("near") or "").strip()
    if not q:
        return jsonify({"error": "q is required"}), 400
    try:
        viewport = {}
        if near:
            geo = _maps.geocode(near)
            viewport = geo.get("viewport", {})
        results = _maps.text_search(f"{q} {near}".strip(), viewport, max_results=8)
        return jsonify({"results": results})
    except GoogleMapsError as exc:
        log.error("search endpoint failed: %s", exc)
        return jsonify({"error": str(exc)}), 502
