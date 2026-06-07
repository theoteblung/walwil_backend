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
