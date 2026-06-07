"""
app/controllers/itinerary_controller.py
========================================
REST endpoints (the "Controller" in MVC) for itinerary generation and for
exposing the category taxonomy to clients (so mobile/web can render sliders
without hardcoding the list).

Routes (all JSON):
  GET  /api/categories              -> the 25 categories (key + EN/ID labels)
  POST /api/itinerary/generate      -> generate a full itinerary
"""

from flask import Blueprint, jsonify, request

from app.models.schemas import GenerateItineraryRequest, ValidationError
from app.models.travel_profile import CATEGORIES
from app.services.itinerary_service import ItineraryService
from app.utils.logger import get_logger

log = get_logger(__name__)

itinerary_bp = Blueprint("itinerary", __name__, url_prefix="/api")

_service = ItineraryService()


@itinerary_bp.get("/categories")
def list_categories():
    """Return the category taxonomy for building the slider UI."""
    return jsonify({
        "categories": [
            {
                "key": c.key,
                "label_en": c.label_en,
                "label_id": c.label_id,
                "is_lodging": c.is_lodging,
            }
            for c in CATEGORIES
        ]
    })


@itinerary_bp.post("/itinerary/generate")
def generate_itinerary():
    """
    Body example:
    {
      "destination": {"name": "Ubud, Bali", "place_id": "..."},
      "hotel": {"name": "...", "place_id": "..."},
      "sliders": {"food_and_drink": 0.9, "nature_and_parks": 0.7, ...},
      "party_size": 2, "transport": "driving", "budget": "medium", "days": 3
    }
    """
    log.info("POST /api/itinerary/generate")
    try:
        body = request.get_json(force=True, silent=False)
    except Exception:  # noqa: BLE001
        return jsonify({"error": "Body must be valid JSON."}), 400

    try:
        req = GenerateItineraryRequest.from_json(body)
    except ValidationError as exc:
        log.warning("Validation error: %s", exc)
        return jsonify({"error": str(exc)}), 422

    try:
        result = _service.generate(req)
        return jsonify(result.to_dict()), 200
    except ValueError as exc:
        # Expected, user-actionable errors (no candidates, etc.)
        log.warning("Generation rejected: %s", exc)
        return jsonify({"error": str(exc)}), 422
    except Exception as exc:  # noqa: BLE001
        # Unexpected - log full traceback to terminal, return 500.
        log.error("Itinerary generation crashed: %s", exc, exc_info=True)
        return jsonify({"error": "Internal error generating itinerary.", "detail": str(exc)}), 500
