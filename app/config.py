"""
app/config.py
=============
Loads settings from config.ini, with environment-variable overrides so the
same image runs in Docker without editing files. Exposes a single `Config`
object that the rest of the app imports.

Precedence (highest first):  environment variable  >  config.ini  >  default.

Env var naming:  [section] key  ->  SECTION_KEY  (upper case).
  [google_maps] api_key      -> GOOGLE_MAPS_API_KEY
  [llm] gemini_model         -> LLM_GEMINI_MODEL
"""

import configparser
import os
from pathlib import Path

from app.utils.logger import get_logger

log = get_logger(__name__)

_BASE_DIR = Path(__file__).resolve().parent.parent
_CONFIG_PATH = _BASE_DIR / "config.ini"


class Config:
    """Typed accessor over config.ini + environment overrides."""

    def __init__(self, path: Path = _CONFIG_PATH):
        self._parser = configparser.ConfigParser()
        if path.exists():
            self._parser.read(path)
            log.info("Loaded config from %s", path)
        else:
            log.warning(
                "config.ini not found at %s - relying on environment variables only. "
                "Copy config.ini.example to config.ini to fix this.", path
            )

    # ---- low level getters (env override aware) ----
    def _get(self, section: str, key: str, default=None) -> str:
        env_key = f"{section}_{key}".upper()
        if env_key in os.environ:
            return os.environ[env_key]
        if self._parser.has_option(section, key):
            return self._parser.get(section, key)
        return default

    def get(self, section: str, key: str, default=None) -> str:
        return self._get(section, key, default)

    def get_int(self, section: str, key: str, default: int = 0) -> int:
        try:
            return int(self._get(section, key, default))
        except (TypeError, ValueError):
            return default

    def get_float(self, section: str, key: str, default: float = 0.0) -> float:
        try:
            return float(self._get(section, key, default))
        except (TypeError, ValueError):
            return default

    def get_bool(self, section: str, key: str, default: bool = False) -> bool:
        val = self._get(section, key, str(default))
        return str(val).strip().lower() in ("1", "true", "yes", "on")

    # ---- convenience properties used across the app ----
    @property
    def google_maps_key(self) -> str:
        return self._get("google_maps", "api_key", "")

    @property
    def llm_provider(self) -> str:
        return (self._get("llm", "provider", "local") or "local").lower()

    @property
    def use_llm_for_profile(self) -> bool:
        """
        Master switch for the profile-derivation step. When false, the
        purpose+places input is mapped via the deterministic table in
        llm_service._fallback_profile instead of calling the model.
        """
        return self.get_bool("llm", "use_for_profile", True)

    @property
    def use_llm_for_itinerary(self) -> bool:
        """
        Master switch for per-day plan generation. When false, every day is
        built by the rules-based scheduler (provider_used = 'fallback'),
        even when an LLM is otherwise reachable.
        """
        return self.get_bool("llm", "use_for_itinerary", True)

    @property
    def gemini_key(self) -> str:
        return self._get("llm", "gemini_api_key", "")

    @property
    def gemini_model(self) -> str:
        return self._get("llm", "gemini_model", "gemini-2.0-flash")

    @property
    def claude_key(self) -> str:
        return self._get("llm", "claude_api_key", "")

    @property
    def claude_model(self) -> str:
        return self._get("llm", "claude_model", "claude-haiku-4-5-20251001")

    @property
    def local_base_url(self) -> str:
        # OpenAI-compatible base URL of a local MLX server.
        return self._get("llm", "local_base_url", "http://localhost:8080/v1")

    @property
    def local_model(self) -> str:
        return self._get("llm", "local_model", "auto")

    @property
    def local_timeout(self) -> int:
        # Local models are slower than cloud APIs; give them room.
        return self.get_int("llm", "local_timeout", 120)

    @property
    def stops_per_day(self) -> int:
        return self.get_int("itinerary", "stops_per_day", 4)

    @property
    def candidate_categories(self) -> int:
        return self.get_int("itinerary", "candidate_categories", 6)

    @property
    def slider_threshold(self) -> float:
        return self.get_float("itinerary", "slider_threshold", 0.15)

    @property
    def weight_slider(self) -> float:
        return self.get_float("itinerary", "score_slider_weight", 0.55)

    @property
    def weight_rating(self) -> float:
        return self.get_float("itinerary", "score_rating_weight", 0.30)

    @property
    def weight_popularity(self) -> float:
        return self.get_float("itinerary", "score_popularity_weight", 0.15)

    @property
    def allow_fallback(self) -> bool:
        return self.get_bool("itinerary", "allow_fallback", True)

    @property
    def max_day_radius_km(self) -> float:
        """
        Max distance (km) from a day's cluster centroid that a backfill or
        swap-in candidate may sit. Prevents 'west Bali -> east Bali' jumps
        when the destination viewport is large.
        """
        return self.get_float("itinerary", "max_day_radius_km", 15.0)

    @property
    def hotel_checkin_hour(self) -> int:
        """Earliest local hour the hotel check-in card may land on day 1."""
        return self.get_int("itinerary", "hotel_checkin_hour", 14)

    @property
    def hotel_checkout_hour(self) -> int:
        """Latest local hour the hotel check-out card may land on the last day."""
        return self.get_int("itinerary", "hotel_checkout_hour", 11)

    @property
    def lunch_hour(self) -> int:
        """Anchor minute-of-day for lunch (e.g. 12 -> aim for ~12:30)."""
        return self.get_int("itinerary", "lunch_hour", 12)

    @property
    def dinner_hour(self) -> int:
        """Anchor minute-of-day for dinner (e.g. 18 -> aim for ~18:00)."""
        return self.get_int("itinerary", "dinner_hour", 18)

    @property
    def road_factor(self) -> float:
        """
        Multiplier from straight-line haversine km to actual road km. ~1.3 is
        typical for arterial-dense cities; bump to 1.5+ for mountainous areas.
        """
        return self.get_float("itinerary", "road_factor", 1.3)

    @property
    def mainland_link_km(self) -> float:
        """
        Candidates whose haversine distance from the hotel/destination anchor
        is <= this many km are kept automatically (assumed drivable on the
        same landmass). Anything beyond this distance gets a Routes API
        verification step before being kept.
        """
        return self.get_float("itinerary", "mainland_link_km", 18.0)

    @property
    def accessibility_far_km(self) -> float:
        """
        Anything beyond this haversine distance from the anchor is dropped
        unconditionally - too far for a sensible day-trip even when drivable.
        """
        return self.get_float("itinerary", "accessibility_far_km", 80.0)

    @property
    def route_enrich_trigger_km(self) -> float:
        """
        When a day's cluster centroid sits this many km or more from the
        anchor, route enrichment kicks in and discovers food + attractions
        along the corridor so the user has a productive day instead of just
        a long drive bracketed by hotel cards.
        """
        return self.get_float("itinerary", "route_enrich_trigger_km", 30.0)

    @property
    def route_enrich_corridor_km(self) -> float:
        """Search radius (km) around each sampled corridor point."""
        return self.get_float("itinerary", "route_enrich_corridor_km", 6.0)

    @property
    def host(self) -> str:
        return self._get("server", "host", "0.0.0.0")

    @property
    def port(self) -> int:
        return self.get_int("server", "port", 8000)

    @property
    def debug(self) -> bool:
        return self.get_bool("server", "debug", True)

    @property
    def log_level(self) -> str:
        return self._get("server", "log_level", "DEBUG")


# Single shared instance.
config = Config()
