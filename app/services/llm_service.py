"""
app/services/llm_service.py
===========================
Provider-agnostic LLM layer. Picks the provider from config (`gemini` cheapest
by default, `claude` optional). Exposes a single method:

    generate_day_plan(day_number, context, candidates) -> dict

It is given a geographically-clustered bucket of candidate POIs for ONE day and
asked to SELECT, ORDER and DESCRIBE the stops (adding times + meal stops). Because
the candidates in the bucket are already physically close (see clustering.py),
the LLM cannot produce an illogical cross-city route - it can only order what
it's given.

The model is forced to reply with strict JSON, which we parse defensively.
On any failure the caller can fall back to a deterministic plan.
"""

import json
import re
from typing import Any, Dict, List

from app.config import config
from app.models.travel_profile import CATEGORIES
from app.utils.logger import get_logger

log = get_logger(__name__)


class LLMError(Exception):
    """Raised when the configured LLM provider fails."""


_SYSTEM = (
    "You are a travel itinerary planner. You receive a list of candidate places "
    "for a SINGLE day, already pre-ordered along the optimal driving route from "
    "the hotel. Your job is to select the best ones and PRESERVE THAT ORDER. "
    "The output schedule MUST follow a single geographic direction - never "
    "back-track. If the route is north -> south, do not later return north; if "
    "it starts west, do not jump east mid-day. Drop a candidate before "
    "re-ordering it across the route. Add a lunch stop (12:00-14:00) and a "
    "dinner stop (17:00-19:00) by picking food candidates that sit between "
    "their neighbours - never detour for a meal. NEVER invent places that "
    "are not in the candidate list. Reply with STRICT JSON only, no markdown."
)


def _build_prompt(day_number: int, context: Dict[str, Any], candidates: List[Dict]) -> str:
    cand_lines = [
        {
            "order_hint": i,
            "place_id": c["place_id"],
            "name": c["name"],
            "category_key": c.get("category_key", ""),
            "rating": c.get("rating", 0),
            "lat": c["lat"],
            "lng": c["lng"],
        }
        for i, c in enumerate(candidates)
    ]
    schema = {
        "title": "short day title",
        "summary": "1-2 sentence overview of the day",
        "stops": [
            {
                "place_id": "from candidates",
                "name": "from candidates",
                "arrival_time": "HH:MM",
                "duration_minutes": 60,
                "description": "one sentence",
            }
        ],
    }
    return (
        f"Trip context: {json.dumps(context)}\n"
        f"This is DAY {day_number}.\n"
        "Candidate places (PRE-ORDERED along the optimal road route from the "
        "hotel - lower order_hint comes first):\n"
        f"{json.dumps(cand_lines, ensure_ascii=False)}\n\n"
        f"Return JSON exactly in this shape:\n{json.dumps(schema)}\n"
        "ROUTING RULES (non-negotiable):\n"
        "  * Keep the candidate order_hint ascending in your output. If you "
        "    must drop one, drop it - DO NOT reorder it ahead of a smaller "
        "    order_hint.\n"
        "  * No back-tracking: every consecutive pair of stops must continue "
        "    in roughly the same compass direction (a stop must be NEARER to "
        "    the previous one than to the hotel anchor unless you've already "
        "    finished the outbound leg).\n"
        "  * Lunch must land between 12:00 and 14:00, dinner between 17:00 "
        "    and 19:00, both using food candidates that sit on the route.\n"
        "Start the day around 09:00. Keep it realistic - do not over-pack."
    )


def _extract_json(text: str) -> Dict[str, Any]:
    """Pull the first JSON object out of a model response, tolerating fences."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise LLMError(f"No JSON object in LLM response: {text[:200]}")
    return json.loads(text[start : end + 1])


class LLMService:
    def __init__(self):
        self.provider = config.llm_provider
        log.info("LLMService using provider=%s", self.provider)

    def available(self) -> bool:
        """True if the selected provider has a usable key configured."""
        if self.provider == "gemini":
            return bool(config.gemini_key) and not config.gemini_key.startswith("YOUR_")
        if self.provider == "claude":
            return bool(config.claude_key) and not config.claude_key.startswith("YOUR_")
        if self.provider == "local":
            # Local MLX server needs no key, just a reachable base URL.
            return bool(config.local_base_url)
        return False

    # ------------------------------------------------------------------ #
    # Profile generation from designer UI input (purpose + place choices).
    # Returns sliders for the 22 predetermined Wala Wili categories AND a
    # list of ad-hoc custom categories for anything that does not fit (e.g.
    # "Temples", "Beaches", "Waterfalls"). The fallback path runs even when
    # no LLM is configured so /api/profile/generate is always usable.
    # ------------------------------------------------------------------ #
    def generate_profile(
        self,
        purpose,
        places: List[str],
        destination: str = "",
        use_llm: bool = True,
    ) -> Dict[str, Any]:
        """
        Map purpose + places to {sliders, custom_categories}.
        When `use_llm=False` (or no LLM is configured), skip the model call
        entirely and use the deterministic mapping. Lets a caller A/B test
        the LLM-derived profile against the rules-based one.
        """
        # Accept either a single purpose string (legacy) or a list (the
        # designer's screen is multi-select).
        if isinstance(purpose, str):
            purposes = [purpose] if purpose.strip() else []
        else:
            purposes = [str(p) for p in (purpose or []) if str(p).strip()]
        if not use_llm:
            log.info("generate_profile: use_llm=False, using deterministic mapping.")
            return _fallback_profile(purposes, places)
        if not self.available():
            log.info("generate_profile: no LLM available, using deterministic mapping.")
            return _fallback_profile(purposes, places)
        prompt = _build_profile_prompt(purposes, places, destination)
        try:
            if self.provider == "gemini":
                raw = self._call_gemini(prompt, system=_PROFILE_SYSTEM)
            elif self.provider == "claude":
                raw = self._call_claude(prompt, system=_PROFILE_SYSTEM)
            elif self.provider == "local":
                raw = self._call_local(prompt, system=_PROFILE_SYSTEM)
            else:
                raise LLMError(f"Unknown provider: {self.provider}")
            
            log.debug(raw)
            parsed = _extract_json(raw)
        except LLMError as exc:
            log.warning("LLM profile generation failed (%s); using fallback.", exc)
            return _fallback_profile(purposes, places)
        return _normalize_profile(parsed)

    def generate_day_plan(
        self, day_number: int, context: Dict[str, Any], candidates: List[Dict]
    ) -> Dict[str, Any]:
        prompt = _build_prompt(day_number, context, candidates)
        log.debug("LLM day %d prompt built (%d candidates)", day_number, len(candidates))
        if self.provider == "gemini":
            raw = self._call_gemini(prompt)
        elif self.provider == "claude":
            raw = self._call_claude(prompt)
        elif self.provider == "local":
            raw = self._call_local(prompt)
        else:
            raise LLMError(f"Unknown provider: {self.provider}")
        parsed = _extract_json(raw)
        log.info("LLM day %d -> %d stops", day_number, len(parsed.get("stops", [])))
        return parsed

    # ---- provider implementations (lazy imports so only one SDK is needed) ----
    def _call_gemini(self, prompt: str, system: str = _SYSTEM) -> str:
        try:
            import google.generativeai as genai
        except ImportError as exc:
            raise LLMError("google-generativeai not installed") from exc
        try:
            genai.configure(api_key=config.gemini_key)
            model = genai.GenerativeModel(
                config.gemini_model, system_instruction=system
            )
            resp = model.generate_content(
                prompt,
                generation_config={"temperature": 0.4, "response_mime_type": "application/json"},
            )
            return resp.text
        except Exception as exc:  # noqa: BLE001
            log.error("Gemini call failed: %s", exc, exc_info=True)
            raise LLMError(str(exc)) from exc

    def _call_claude(self, prompt: str, system: str = _SYSTEM) -> str:
        try:
            import anthropic
        except ImportError as exc:
            raise LLMError("anthropic not installed") from exc
        try:
            client = anthropic.Anthropic(api_key=config.claude_key)
            msg = client.messages.create(
                model=config.claude_model,
                max_tokens=2000,
                system=system,
                messages=[{"role": "user", "content": prompt}],
            )
            return "".join(block.text for block in msg.content if block.type == "text")
        except Exception as exc:  # noqa: BLE001
            log.error("Claude call failed: %s", exc, exc_info=True)
            raise LLMError(str(exc)) from exc

    def _resolve_local_model(self) -> str:
        """
        Which model name to send. If config local_model is 'auto' or blank, ask
        the local server (LM Studio / MLX) what's loaded and use the first one -
        so you don't have to hand-match LM Studio's model id.
        """
        m = (config.local_model or "").strip()
        if m and m.lower() != "auto":
            return m
        import requests
        url = config.local_base_url.rstrip("/") + "/models"
        try:
            data = requests.get(url, timeout=10).json()
            models = data.get("data", [])
            if models:
                mid = models[0].get("id", "")
                log.info("Local model auto-resolved to %r", mid)
                return mid
        except Exception as exc:  # noqa: BLE001
            log.warning("Could not auto-detect local model from %s: %s", url, exc)
        raise LLMError(
            "Set [llm] local_model in config.ini (auto-detect failed - is the "
            "local server running?)."
        )

    def _call_local(self, prompt: str, system: str = _SYSTEM) -> str:
        """
        Call a local OpenAI-compatible server. Works with BOTH:
          * LM Studio   - start its local server (Developer tab), note the port
          * Apple MLX   - mlx_lm.server --model <repo> --port 8080
        No SDK or API key needed - just an HTTP POST to /v1/chat/completions.
        Lets you test the whole pipeline for free before paying for Gemini/Claude.

        Handles "thinking" models (e.g. Qwen3): we append /no_think to skip the
        chain-of-thought (otherwise it burns the whole token budget reasoning and
        returns empty content), force JSON output, and as a last resort read the
        reasoning field if the content field comes back empty.
        """
        import requests
        url = config.local_base_url.rstrip("/") + "/chat/completions"
        model = self._resolve_local_model()
        # "/no_think" disables Qwen3-style thinking; harmless to other models.
        system_msg = system + " /no_think"
        try:
            resp = requests.post(
                url,
                headers={"Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_msg},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.3,
                    "max_tokens": 2000,
                    # Force valid JSON so the model can't ramble in prose.
                    "response_format": {"type": "text"},
                    # Belt & suspenders for servers that read this flag.
                    "chat_template_kwargs": {"enable_thinking": False},
                },
                timeout=config.local_timeout,
            )
            log.debug(resp.raw)
            data = resp.json()
            if "choices" not in data:
                raise LLMError(f"Local server error: {str(data)[:200]}")
            msg = data["choices"][0].get("message", {})
            content = (msg.get("content") or "").strip()
            if not content:
                # Thinking model returned everything in the reasoning field.
                content = (msg.get("reasoning_content") or "").strip()
            if not content:
                raise LLMError(
                    "Local model returned empty content (likely a thinking model "
                    "that ran out of tokens before answering). Try a non-thinking "
                    "model such as Qwen3-4B-Instruct-2507."
                )
            return content
        except LLMError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.error("Local LLM call failed (%s): %s", url, exc, exc_info=True)
            raise LLMError(str(exc)) from exc


# ===================================================================== #
#  Profile generation: purpose + place choices -> sliders + custom cats
# ===================================================================== #

_PROFILE_SYSTEM = (
    "You translate a traveller's purpose and chosen place types into a Wala Wili "
    "interest profile. You output STRICT JSON only. The profile has two parts: "
    "(1) sliders, a confidence 0.0-1.0 per predetermined category that controls "
    "how strongly the planner searches for that category; (2) custom_categories, "
    "ad-hoc categories for any user choice that does NOT map cleanly to a "
    "predetermined category - each one supplies Google Places search terms and "
    "includedType values so the backend can search for it. Never invent new "
    "predetermined categories; only emit custom ones for unmatched choices."
)


def _build_profile_prompt(purposes: List[str], places: List[str], destination: str) -> str:
    cat_lines = [
        {"key": c.key, "label_en": c.label_en, "search_terms": c.search_terms}
        for c in CATEGORIES if not c.is_lodging
    ]
    schema = {
        "sliders": {"<category_key>": 0.0},
        "custom_categories": [
            {
                "key": "snake_case_key",
                "label_en": "Display label",
                "search_terms": ["query fragment", "..."],
                "places_types": ["google_places_included_type", "..."],
                "confidence": 0.0,
            }
        ],
    }
    purpose_str = ", ".join(purposes) if purposes else "unspecified"
    return (
        f"Traveller purposes (one or more): {purpose_str}\n"
        f"Chosen place types: {json.dumps(places, ensure_ascii=False)}\n"
        f"Destination: {destination or 'unspecified'}\n\n"
        f"Predetermined Wala Wili categories you may use in sliders:\n"
        f"{json.dumps(cat_lines, ensure_ascii=False)}\n\n"
        f"Output strict JSON in this shape (omit keys with 0 confidence):\n"
        f"{json.dumps(schema)}\n"
        f"Rules:\n"
        f"- Combine ALL chosen purposes. If a user picks 'Adventure' AND "
        f"'Honeymoon', boost BOTH adventure-relevant categories (outdoor, nature, "
        f"water sports) AND honeymoon-relevant ones (spa, sit-down dining) - "
        f"don't pick a favourite.\n"
        f"- Map every chosen place type. If it overlaps a predetermined category, "
        f"raise that slider (0.7-1.0). If not, emit a custom_categories entry.\n"
        f"- Set lower-but-nonzero sliders (0.2-0.5) on related categories so the "
        f"day has variety (e.g. honeymoon -> spa_and_wellness, cafes).\n"
        f"- places_types values must be valid Google Places API (New) includedType "
        f"strings (e.g. 'hindu_temple', 'beach', 'waterfall', 'tourist_attraction')."
    )


# Best-effort mapping when the LLM is unavailable. Keeps the new flow functional
# in `local` mode with no model loaded, and also seeds tests. Keys map either to
# predetermined category keys (sliders bump) or to a custom-category template.
_PURPOSE_BUMPS: Dict[str, Dict[str, float]] = {
    "relaxed holiday": {"spa_and_wellness": 0.8, "cafes": 0.7, "nature_and_parks": 0.7},
    "honeymoon": {"spa_and_wellness": 0.85, "sit_down_dining": 0.85, "nature_and_parks": 0.7,
                   "sights_and_landmarks": 0.6},
    "adventure": {"outdoor_activities": 0.95, "nature_and_parks": 0.8,
                   "boat_tours_and_water_sports": 0.7},
    "business": {"cafes": 0.7, "sit_down_dining": 0.7, "shopping": 0.5},
    "family trip": {"zoos_and_aquariums": 0.85, "water_and_amusement_parks": 0.85,
                     "nature_and_parks": 0.7, "food_and_drink": 0.7},
    "culture & history": {"museums": 0.95, "sights_and_landmarks": 0.9,
                            "tours": 0.7, "cities": 0.6},
}

# Direct lookups for the design's place chips. Values either name a predetermined
# category to bump OR a "custom" template the fallback emits as custom_categories.
_PLACE_MAP: Dict[str, Any] = {
    "beaches": {"custom": {"key": "beaches", "label_en": "Beaches",
                            "search_terms": ["beach", "shoreline"],
                            "places_types": ["beach", "tourist_attraction"]}},
    "cafés": "cafes",
    "cafes": "cafes",
    "temples": {"custom": {"key": "temples", "label_en": "Temples",
                            "search_terms": ["temple", "shrine", "place of worship"],
                            "places_types": ["hindu_temple", "place_of_worship",
                                              "buddhist_temple"]}},
    "nature": "nature_and_parks",
    "shopping": "shopping",
    "arts & museums": "museums",
    "museums": "museums",
    "waterfalls": {"custom": {"key": "waterfalls", "label_en": "Waterfalls",
                                "search_terms": ["waterfall", "cascade"],
                                "places_types": ["tourist_attraction"]}},
    "nightlife": "nightlife",
    "food": "food_and_drink",
    "restaurants": "sit_down_dining",
    "spa": "spa_and_wellness",
    "hiking": "outdoor_activities",
    "tours": "tours",
}


def _fallback_profile(purposes, places: List[str]) -> Dict[str, Any]:
    """Deterministic mapping used when the LLM is offline or fails."""
    if isinstance(purposes, str):
        purposes = [purposes] if purposes.strip() else []
    sliders: Dict[str, float] = {}
    custom: List[Dict[str, Any]] = []
    # Combine bumps from every chosen purpose (max-merge so the strongest
    # signal wins per category).
    for p in purposes or []:
        for k, v in _PURPOSE_BUMPS.get(p.lower(), {}).items():
            sliders[k] = max(sliders.get(k, 0.0), v)

    for raw in places or []:
        key = str(raw).strip().lower()
        mapping = _PLACE_MAP.get(key)
        if mapping is None:
            # Unknown chip - keep it as a custom category with literal search.
            custom.append({
                "key": re.sub(r"[^a-z0-9_]+", "_", key) or "custom",
                "label_en": str(raw),
                "search_terms": [str(raw)],
                "places_types": ["tourist_attraction"],
                "confidence": 0.75,
            })
            continue
        if isinstance(mapping, str):
            sliders[mapping] = max(sliders.get(mapping, 0.0), 0.85)
        elif isinstance(mapping, dict) and "custom" in mapping:
            tmpl = mapping["custom"]
            custom.append({**tmpl, "confidence": 0.85})
    return {"sliders": sliders, "custom_categories": custom}


def _normalize_profile(parsed: Dict[str, Any]) -> Dict[str, Any]:
    """Clamp slider values to 0..1, drop unknown keys, sanity-check custom items."""
    from app.models.travel_profile import CATEGORY_BY_KEY  # local import: cycle-safe
    sliders_in = parsed.get("sliders") or {}
    sliders: Dict[str, float] = {}
    for k, v in sliders_in.items():
        if k in CATEGORY_BY_KEY and not CATEGORY_BY_KEY[k].is_lodging:
            try:
                sliders[k] = max(0.0, min(1.0, float(v)))
            except (TypeError, ValueError):
                continue
    raw_custom = parsed.get("custom_categories") or []
    custom: List[Dict[str, Any]] = []
    for item in raw_custom:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key", "")).strip()
        if not key:
            continue
        st = item.get("search_terms") or []
        pt = item.get("places_types") or []
        if not isinstance(st, list) or not st:
            continue
        try:
            conf = float(item.get("confidence", 0.7))
        except (TypeError, ValueError):
            conf = 0.7
        custom.append({
            "key": re.sub(r"[^a-z0-9_]+", "_", key.lower()) or "custom",
            "label_en": str(item.get("label_en", key)),
            "search_terms": [str(s) for s in st],
            "places_types": [str(t) for t in (pt if isinstance(pt, list) else [])],
            "confidence": max(0.0, min(1.0, conf)),
        })
    return {"sliders": sliders, "custom_categories": custom}
