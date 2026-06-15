"""
app/models/schemas.py
======================
Plain dataclasses describing the JSON shapes that cross the REST boundary.
Kept framework-free so they're easy to reuse and unit-test.

  GenerateItineraryRequest  -> parsed from the POST body of /api/itinerary/generate
  POIStop / DayPlan / ItineraryResponse -> the structured output returned to clients
"""

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List

from app.models.travel_profile import TravelProfile, CATEGORY_BY_KEY


class ValidationError(Exception):
    """Raised when an incoming request body is malformed."""


@dataclass
class GenerateItineraryRequest:
    """Validated representation of the itinerary-generation request body."""
    profile: TravelProfile

    @staticmethod
    def from_json(body: Dict[str, Any]) -> "GenerateItineraryRequest":
        if not isinstance(body, dict):
            raise ValidationError("Request body must be a JSON object.")

        dest = body.get("destination") or {}
        if not dest.get("name"):
            raise ValidationError("destination.name is required.")

        sliders_in = body.get("sliders") or {}
        if not isinstance(sliders_in, dict) or not sliders_in:
            raise ValidationError("sliders object is required (category_key -> 0..1).")

        sliders: Dict[str, float] = {}
        for key, val in sliders_in.items():
            if key not in CATEGORY_BY_KEY:
                raise ValidationError(f"Unknown category key: {key}")
            try:
                f = float(val)
            except (TypeError, ValueError):
                raise ValidationError(f"Slider value for {key} must be a number.")
            sliders[key] = max(0.0, min(1.0, f))

        days = int(body.get("days", 3))
        if days < 1 or days > 30:
            raise ValidationError("days must be between 1 and 30.")

        # Transport: accept a list ("transports") or a single "transport".
        valid_modes = {"driving", "walking", "bicycling", "train", "bus", "transit"}
        transports = body.get("transports")
        if not transports:
            single = body.get("transport", "driving")
            transports = [single]
        transports = [m for m in transports if m in valid_modes] or ["driving"]

        # Hour range the itinerary should fill (24h clock).
        start_hour = int(body.get("start_hour", 9))
        end_hour = int(body.get("end_hour", 21))
        if not (0 <= start_hour < end_hour <= 24):
            raise ValidationError("start_hour/end_hour must satisfy 0 <= start < end <= 24.")

        hotel = body.get("hotel") or {}

        # --- Arrival / return ----------------------------------------------
        valid_arrival = {"flight", "driving", "train", "bus", "ferry", ""}
        arrival = body.get("arrival") or {}
        arrival_mode = str(arrival.get("mode", "")).lower()
        if arrival_mode and arrival_mode not in valid_arrival:
            raise ValidationError(
                f"arrival.mode must be one of {sorted(valid_arrival - {''})}."
            )
        arrival_from_obj = arrival.get("from") or {}
        if isinstance(arrival_from_obj, str):
            arrival_from = arrival_from_obj
            arrival_from_place_id = ""
        else:
            arrival_from = str(arrival_from_obj.get("name", ""))
            arrival_from_place_id = str(arrival_from_obj.get("place_id", ""))

        ret = body.get("return") or {}
        return_mode = str(ret.get("mode", arrival_mode)).lower()
        if return_mode and return_mode not in valid_arrival:
            raise ValidationError(
                f"return.mode must be one of {sorted(valid_arrival - {''})}."
            )
        return_to_obj = ret.get("to") or arrival_from_obj
        if isinstance(return_to_obj, str):
            return_to = return_to_obj
        else:
            return_to = str(return_to_obj.get("name", arrival_from))

        # --- Custom categories (from LLM profile generator) ----------------
        custom_in = body.get("custom_categories") or []
        if not isinstance(custom_in, list):
            raise ValidationError("custom_categories must be a list.")
        custom_categories = []
        for idx, item in enumerate(custom_in):
            if not isinstance(item, dict):
                raise ValidationError(f"custom_categories[{idx}] must be an object.")
            key = str(item.get("key", "")).strip()
            if not key:
                raise ValidationError(f"custom_categories[{idx}].key is required.")
            search_terms = item.get("search_terms") or []
            if not isinstance(search_terms, list) or not search_terms:
                raise ValidationError(
                    f"custom_categories[{idx}].search_terms must be a non-empty list."
                )
            places_types = item.get("places_types") or []
            if not isinstance(places_types, list):
                raise ValidationError(
                    f"custom_categories[{idx}].places_types must be a list."
                )
            try:
                conf = float(item.get("confidence", 0.7))
            except (TypeError, ValueError):
                conf = 0.7
            custom_categories.append({
                "key": key,
                "label_en": str(item.get("label_en", key)),
                "search_terms": [str(s) for s in search_terms],
                "places_types": [str(t) for t in places_types],
                "confidence": max(0.0, min(1.0, conf)),
            })

        profile = TravelProfile(
            sliders=sliders,
            party_size=int(body.get("party_size", 1)),
            transport=transports[0],
            transports=transports,
            budget=str(body.get("budget", "medium")),
            days=days,
            start_hour=start_hour,
            end_hour=end_hour,
            destination=dest.get("name", ""),
            destination_place_id=dest.get("place_id", ""),
            hotel_name=hotel.get("name", ""),
            hotel_place_id=hotel.get("place_id", ""),
            arrival_mode=arrival_mode,
            arrival_from=arrival_from,
            arrival_from_place_id=arrival_from_place_id,
            return_mode=return_mode,
            return_to=return_to,
            custom_categories=custom_categories,
        )
        return GenerateItineraryRequest(profile=profile)


@dataclass
class POIStop:
    """A single place visited within a day."""
    name: str
    place_id: str
    category_key: str
    lat: float
    lng: float
    arrival_time: str = ""          # "09:30"
    duration_minutes: int = 60
    description: str = ""
    rating: float = 0.0
    est_cost: str = ""              # free text; ticket price if known
    travel_mode: str = "driving"   # how to reach this stop (with fallback)
    travel_minutes: int = 0        # estimated minutes from the previous stop
    source: str = "generated"      # "generated" | "user_added" | "arrival" | "return"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DayPlan:
    """One day of the itinerary."""
    day_number: int
    title: str
    summary: str
    stops: List[POIStop] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "day_number": self.day_number,
            "title": self.title,
            "summary": self.summary,
            "stops": [s.to_dict() for s in self.stops],
        }


@dataclass
class ItineraryResponse:
    """Top-level response for /api/itinerary/generate."""
    destination: str
    days: List[DayPlan]
    provider_used: str              # "gemini" | "claude" | "local" | "fallback"
    hotel: Dict[str, Any] = field(default_factory=dict)  # {name, lat, lng} or {}
    debug: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "destination": self.destination,
            "day_count": len(self.days),
            "provider_used": self.provider_used,
            "hotel": self.hotel,
            "days": [d.to_dict() for d in self.days],
            "debug": self.debug,
        }
