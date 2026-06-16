"""
app/controllers/itinerary_controller.py
========================================
REST endpoints for itinerary generation.

Routes (all JSON unless noted):
  GET  /api/categories                  -> the predetermined category taxonomy
  POST /api/profile/generate            -> sliders + custom categories from
                                            purpose + places (LLM analysis)
  POST /api/itinerary/generate          -> generate from explicit sliders
  POST /api/itinerary/plan              -> ONE-SHOT: purpose+places ->
                                            keywords + Google searches + schedule
  POST /api/itinerary/plan/stream       -> same as /plan but Server-Sent
                                            Events. Long-running work streams
                                            progress so neither browsers nor
                                            mobile clients hit request
                                            timeouts and don't have to poll.
"""

import json
from queue import Queue, Empty
from threading import Thread

from flask import Blueprint, Response, jsonify, request, stream_with_context

from app.models.schemas import GenerateItineraryRequest, ValidationError
from app.models.travel_profile import CATEGORIES
from app.services.google_maps_service import begin_search_log, consume_search_log
from app.services.itinerary_service import ItineraryService
from app.services.llm_service import LLMService
from app.utils.logger import get_logger

log = get_logger(__name__)

itinerary_bp = Blueprint("itinerary", __name__, url_prefix="/api")

_service = ItineraryService()
_llm = LLMService()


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


# --------------------------------------------------------------------------- #
# Shared helpers for /profile, /plan, /plan/stream
# --------------------------------------------------------------------------- #
def _normalize_purposes(raw):
    if isinstance(raw, str):
        return [raw.strip()] if raw.strip() else []
    if isinstance(raw, list):
        return [str(p).strip() for p in raw if str(p).strip()]
    return None  # invalid


def _run_plan(body, on_stage=None):
    """
    Pure-Python implementation of the combined plan flow. Shared by the
    synchronous /plan endpoint and the SSE /plan/stream variant.

    Returns a dict ready to ship to the client:
      {
        "profile": { purposes, places, sliders, custom_categories },
        "search_queries": [ {query, included_type, result_count, result_names}, ... ],
        "itinerary": { ...ItineraryResponse... },
      }
    Raises ValidationError / ValueError on user-actionable problems.
    """
    purposes = _normalize_purposes(body.get("purpose") or [])
    if purposes is None:
        raise ValidationError("purpose must be a string or list of strings.")
    places = body.get("places") or []
    if not isinstance(places, list):
        raise ValidationError("places must be a list of strings.")
    dest_name = ((body.get("destination") or {}).get("name") if isinstance(body.get("destination"), dict)
                  else str(body.get("destination") or "")).strip()

    # Reset Google Maps search log so consume_search_log() captures only this
    # request's calls (thread-local; safe under concurrent Flask requests).
    begin_search_log()

    # Step 1: LLM derives sliders + custom_categories from purpose/places.
    if on_stage:
        on_stage("profile_started", purposes=purposes, places=places, destination=dest_name)
    profile = _llm.generate_profile(purpose=purposes, places=places, destination=dest_name)
    if on_stage:
        on_stage(
            "profile_ready",
            sliders=profile.get("sliders", {}),
            custom_categories=profile.get("custom_categories", []),
        )

    # Step 2: Splice the LLM profile into the itinerary request body and parse.
    body_for_itin = dict(body)
    body_for_itin["sliders"] = profile.get("sliders", {})
    body_for_itin["custom_categories"] = profile.get("custom_categories", [])
    req = GenerateItineraryRequest.from_json(body_for_itin)

    # Step 3: Run the planner, forwarding each pipeline stage to the client.
    result = _service.generate(req, on_stage=on_stage)

    # Step 4: Drain the Google Maps search log produced during this request.
    search_queries = consume_search_log()

    return {
        "profile": {
            "purposes": purposes,
            "places": places,
            "sliders": profile.get("sliders", {}),
            "custom_categories": profile.get("custom_categories", []),
        },
        "search_queries": search_queries,
        "itinerary": result.to_dict(),
    }


# --------------------------------------------------------------------------- #
# Existing endpoints (kept for backwards compatibility)
# --------------------------------------------------------------------------- #
@itinerary_bp.post("/profile/generate")
def generate_profile():
    """Sliders + custom categories from purpose + places."""
    log.info("POST /api/profile/generate")
    try:
        body = request.get_json(force=True, silent=False) or {}
    except Exception:  # noqa: BLE001
        return jsonify({"error": "Body must be valid JSON."}), 400
    purposes = _normalize_purposes(body.get("purpose") or [])
    if purposes is None:
        return jsonify({"error": "purpose must be a string or list of strings."}), 422
    places = body.get("places") or []
    if not isinstance(places, list):
        return jsonify({"error": "places must be a list of strings."}), 422
    destination = str(body.get("destination") or "").strip()
    try:
        result = _llm.generate_profile(purpose=purposes, places=places, destination=destination)
    except Exception as exc:  # noqa: BLE001
        log.error("Profile generation crashed: %s", exc, exc_info=True)
        return jsonify({"error": "Internal error generating profile.",
                        "detail": str(exc)}), 500
    return jsonify(result), 200


@itinerary_bp.post("/itinerary/generate")
def generate_itinerary():
    """Lower-level endpoint: caller supplies sliders directly."""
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
        begin_search_log()
        result = _service.generate(req)
        return jsonify({**result.to_dict(), "search_queries": consume_search_log()}), 200
    except ValueError as exc:
        log.warning("Generation rejected: %s", exc)
        return jsonify({"error": str(exc)}), 422
    except Exception as exc:  # noqa: BLE001
        log.error("Itinerary generation crashed: %s", exc, exc_info=True)
        return jsonify({"error": "Internal error generating itinerary.", "detail": str(exc)}), 500


# --------------------------------------------------------------------------- #
# One-shot combined endpoints
# --------------------------------------------------------------------------- #
@itinerary_bp.post("/itinerary/plan")
def plan_itinerary():
    """
    One-shot: takes purpose + places + trip params. Returns the LLM-derived
    keywords (sliders + custom categories), the per-call Google Maps search
    log (so you can validate exactly what queries were sent), and the final
    schedule - all in one response. Synchronous; can block for the full
    generation duration (~10-60s).
    """
    log.info("POST /api/itinerary/plan")
    try:
        body = request.get_json(force=True, silent=False) or {}
    except Exception:  # noqa: BLE001
        return jsonify({"error": "Body must be valid JSON."}), 400
    try:
        payload = _run_plan(body)
        return jsonify(payload), 200
    except ValidationError as exc:
        return jsonify({"error": str(exc)}), 422
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 422
    except Exception as exc:  # noqa: BLE001
        log.error("plan crashed: %s", exc, exc_info=True)
        return jsonify({"error": "Internal error.", "detail": str(exc)}), 500


def _sse_pack(event: str, data) -> str:
    """Format one Server-Sent Event chunk (`event:` + multi-line `data:`)."""
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


@itinerary_bp.post("/itinerary/plan/stream")
def plan_itinerary_stream():
    """
    Same input as /plan, but returns Server-Sent Events:

      event: stage      -> pipeline milestone (discovery, clustering, ...)
      event: profile    -> LLM-derived sliders + custom_categories
      event: result     -> the full payload (profile + search_queries + itinerary)
      event: error      -> something went wrong (message in `data`)

    The connection stays open with periodic `: heartbeat` comments so
    intermediate proxies / mobile networks never time it out. Clients read
    incrementally - no polling required.
    """
    log.info("POST /api/itinerary/plan/stream")
    try:
        body = request.get_json(force=True, silent=False) or {}
    except Exception:  # noqa: BLE001
        return Response(_sse_pack("error", {"error": "Body must be valid JSON."}),
                        mimetype="text/event-stream", status=400)

    q: "Queue" = Queue()
    SENTINEL = object()

    def on_stage(name, **info):
        q.put(("stage", {"stage": name, **info}))

    def runner():
        try:
            payload = _run_plan(body, on_stage=on_stage)
            q.put(("profile", payload["profile"]))
            q.put(("result", payload))
        except ValidationError as exc:
            q.put(("error", {"error": str(exc), "status": 422}))
        except ValueError as exc:
            q.put(("error", {"error": str(exc), "status": 422}))
        except Exception as exc:  # noqa: BLE001
            log.error("stream runner crashed: %s", exc, exc_info=True)
            q.put(("error", {"error": str(exc), "status": 500}))
        finally:
            q.put(SENTINEL)

    Thread(target=runner, daemon=True).start()

    @stream_with_context
    def event_stream():
        # Initial hello so the client knows the stream is alive.
        yield _sse_pack("hello", {"ok": True})
        while True:
            try:
                item = q.get(timeout=10)
            except Empty:
                # No event in 10s - emit a comment to keep the socket warm.
                yield ": heartbeat\n\n"
                continue
            if item is SENTINEL:
                return
            event_name, data = item
            yield _sse_pack(event_name, data)

    headers = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",   # disable nginx buffering if behind one
        "Connection": "keep-alive",
    }
    return Response(event_stream(), mimetype="text/event-stream", headers=headers)
