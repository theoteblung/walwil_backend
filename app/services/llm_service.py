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
from app.utils.logger import get_logger

log = get_logger(__name__)


class LLMError(Exception):
    """Raised when the configured LLM provider fails."""


_SYSTEM = (
    "You are a travel itinerary planner. You receive a list of candidate places "
    "for a SINGLE day that are already geographically close together. Select and "
    "order the best ones into a realistic day, assign arrival times and visit "
    "durations, write a one-sentence description per stop, and add a meal stop at "
    "lunch/dinner if a food place is available. NEVER invent places that are not "
    "in the candidate list. Reply with STRICT JSON only, no markdown."
)


def _build_prompt(day_number: int, context: Dict[str, Any], candidates: List[Dict]) -> str:
    cand_lines = [
        {
            "place_id": c["place_id"],
            "name": c["name"],
            "category_key": c.get("category_key", ""),
            "rating": c.get("rating", 0),
            "lat": c["lat"],
            "lng": c["lng"],
        }
        for c in candidates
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
        f"Candidate places (already near each other):\n{json.dumps(cand_lines, ensure_ascii=False)}\n\n"
        f"Return JSON exactly in this shape:\n{json.dumps(schema)}\n"
        f"Start the day around 09:00. Keep it realistic - do not over-pack."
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
    def _call_gemini(self, prompt: str) -> str:
        try:
            import google.generativeai as genai
        except ImportError as exc:
            raise LLMError("google-generativeai not installed") from exc
        try:
            genai.configure(api_key=config.gemini_key)
            model = genai.GenerativeModel(
                config.gemini_model, system_instruction=_SYSTEM
            )
            resp = model.generate_content(
                prompt,
                generation_config={"temperature": 0.4, "response_mime_type": "application/json"},
            )
            return resp.text
        except Exception as exc:  # noqa: BLE001
            log.error("Gemini call failed: %s", exc, exc_info=True)
            raise LLMError(str(exc)) from exc

    def _call_claude(self, prompt: str) -> str:
        try:
            import anthropic
        except ImportError as exc:
            raise LLMError("anthropic not installed") from exc
        try:
            client = anthropic.Anthropic(api_key=config.claude_key)
            msg = client.messages.create(
                model=config.claude_model,
                max_tokens=2000,
                system=_SYSTEM,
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

    def _call_local(self, prompt: str) -> str:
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
        system_msg = _SYSTEM + " /no_think"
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
                    "response_format": {"type": "json_object"},
                    # Belt & suspenders for servers that read this flag.
                    "chat_template_kwargs": {"enable_thinking": False},
                },
                timeout=config.local_timeout,
            )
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
