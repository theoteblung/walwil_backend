"""
app/services/itinerary_service.py
=================================
Orchestrates the full generation pipeline (the "ViewModel"/business layer):

  1. Geocode the destination (+ hotel anchor).
  2. From the sliders, pick the wanted categories (above threshold, by score).
  3. Text-search Google for candidate POIs per category (within the viewport).
  4. Score + dedupe candidates  ->  priority ranking.
  5. Select enough for the trip and CLUSTER them into geographically-coherent
     day-buckets (this guarantees logical routing).
  6. For each day, the LLM selects/orders/describes stops from that day's bucket.
     If the LLM is unavailable, a deterministic fallback builds the day instead.
  7. (Optional) Routes API refines intra-day order; otherwise nearest-neighbour.

Each stage logs a debug report and contributes to the `debug` block returned to
the client, so a broken stage is obvious in the terminal AND in the response.
"""

import math
from typing import Any, Dict, List, Optional

from app.config import config
from app.models.schemas import GenerateItineraryRequest, ItineraryResponse, DayPlan, POIStop
from app.models.travel_profile import (
    TravelProfile, CATEGORY_BY_KEY,
    duration_for, period_for, PERIOD_EARLIEST_HOUR,
)
from app.services.clustering import cluster_into_days, nearest_neighbour_order, haversine_km
from app.services.google_maps_service import GoogleMapsService, GoogleMapsError
from app.services.llm_service import LLMService, LLMError
from app.utils.logger import get_logger

log = get_logger(__name__)


class CancelledError(Exception):
    """Raised when the caller's cancel_check() returns True between days."""


class ItineraryService:
    def __init__(self, maps: GoogleMapsService = None, llm: LLMService = None):
        self.maps = maps or GoogleMapsService()
        self.llm = llm or LLMService()

    # ================================================================== #
    # PUBLIC ENTRY POINT
    # ================================================================== #
    def generate(self, req: GenerateItineraryRequest, on_stage=None,
                 use_llm_for_days: bool = True,
                 on_day_complete=None, cancel_check=None) -> ItineraryResponse:
        """
        Run the full pipeline.
          * `on_stage(name, **info)` - called at every pipeline milestone so a
            streaming caller can forward progress to the client without polling.
          * `on_day_complete(day_plan)` - called as soon as each day finishes
            (with arrival/return cards already applied where relevant). The
            streaming caller emits a `day` SSE event from this so the client
            can render day 1 while day 2 is still being computed.
          * `cancel_check()` - returns True to abort generation between days.
            Set by the controller when the client disconnects (browser
            AbortController / mobile URLSessionTask.cancel). When True is
            returned, generate() raises CancelledError; already-emitted days
            stay valid on the client side.
          * `use_llm_for_days=False` forces the deterministic rules-based
            scheduler for every day, even when the LLM is otherwise reachable.
        """
        profile = req.profile
        debug: Dict[str, Any] = {"stages": []}

        def stage(name: str, **info):
            debug["stages"].append({"stage": name, **info})
            log.info("STAGE %s | %s", name, info)
            if on_stage is not None:
                try:
                    on_stage(name, **info)
                except Exception as exc:  # noqa: BLE001
                    log.warning("on_stage callback raised: %s", exc)

        # --- 1. Geocode destination ---
        geo = self.maps.geocode(profile.destination)
        viewport = geo.get("viewport", {})
        anchor, hotel_info = self._resolve_anchor(profile, geo)
        stage("geocode", destination=geo["name"], anchor=anchor)

        # --- 2. Wanted categories (predetermined + custom from LLM profile) ---
        wanted = profile.wanted_categories(config.slider_threshold)[: config.candidate_categories]
        stage(
            "categories",
            wanted=[c.key for c in wanted],
            custom=[cc.get("key") for cc in profile.custom_categories],
        )
        if not wanted and not profile.custom_categories:
            raise ValueError("No categories above slider threshold - nothing to plan.")

        # --- 3. Candidate discovery (wanted categories = PRIORITY) ---
        candidates = self._discover_candidates(profile, wanted, viewport)
        stage("discovery", wanted_count=len(candidates))

        # --- 3b. Backfill with popular places so no day ends up sparse.
        # Interests rank what the user prefers, but if their chosen categories
        # don't yield enough places we top up with the city's popular spots.
        # Per-day capacity is driven by the user's hour range: a longer day
        # (e.g. 09:00-21:00) fits more stops, including the evening.
        per_day = self._slots_for_window(profile)
        target = per_day * profile.days
        if len(candidates) < target * 2:
            extra = self._discover_popular(profile, viewport, seen={c["place_id"] for c in candidates})
            candidates.extend(extra)
            stage("backfill", added=len(extra), total=len(candidates))
        if not candidates:
            raise ValueError("No candidate places found for this destination/profile.")

        # --- 3c. Drop POIs that aren't land-connected to the anchor. ---
        # Without this, k-means happily puts a Nusa Penida (ferry-only) POI in
        # a Ubud cluster because their lat/lng centroids look "close". The
        # connectivity check keeps only candidates that can be reached via
        # short hops from the anchor; islands across open water self-isolate.
        before = len(candidates)
        candidates = self._filter_to_anchor_component(candidates, anchor)
        dropped = before - len(candidates)
        if dropped:
            stage("accessibility_filter", kept=len(candidates), dropped=dropped,
                  link_km=config.mainland_link_km)
        if not candidates:
            raise ValueError(
                "No accessible candidates within the same landmass as the hotel/destination."
            )

        # --- 4. Score + sort (interest slider is a weight, not a filter) ---
        for c in candidates:
            c["score"] = self._score(c, profile)
        candidates.sort(key=lambda c: c["score"], reverse=True)

        # --- 5. Select a generous pool, cluster into days, then FILL each day ---
        pool = candidates[: max(target * 2, target)]
        buckets = cluster_into_days(pool, k=profile.days)
        buckets.sort(key=lambda b: self._bucket_distance(b, anchor))
        # Even out the days: pull nearest leftovers into any thin day.
        assigned_ids = {c["place_id"] for b in buckets for c in b}
        leftovers = [c for c in candidates if c["place_id"] not in assigned_ids]
        buckets = self._fill_days(buckets, leftovers, per_day)
        # Stage-2 local search (Google Research method): refine day assignments.
        buckets = self._optimize_assignment(buckets, anchor, profile)
        stage("clustering", buckets=[len(b) for b in buckets])

        # --- 5b. Route enrichment for long-drive days ---------------------
        # If a day's cluster sits far from the anchor (e.g. Tirta Gangga ~80 km
        # from a Nusa Dua hotel) the bucket may only contain that one POI.
        # Discover restaurants + attractions along the corridor so the day has
        # somewhere to lunch / dine / sightsee on the way there and back.
        enriched_counts = []
        for idx in range(len(buckets)):
            before = len(buckets[idx])
            buckets[idx] = self._enrich_route_with_waypoints(buckets[idx], anchor, profile)
            enriched_counts.append(len(buckets[idx]) - before)
        if any(enriched_counts):
            stage("route_enrichment", added_per_day=enriched_counts)

        # --- 6. Pre-compute arrival/return cards so we know how much of day 1
        # and the last day is eaten by travel BEFORE we schedule POIs. The
        # arrival cards always start at the origin city; their total duration
        # determines when day-1 POIs may start.
        arrival_start = self._pick_arrival_start(profile)
        arrival_cards: List[POIStop] = []
        if profile.arrival_mode:
            arrival_cards = self._build_arrival_stops(profile, geo, hotel_info, arrival_start)
            if arrival_cards:
                stage("arrival",
                      mode=profile.arrival_mode,
                      starts=arrival_cards[0].arrival_time,
                      cards=[s.name for s in arrival_cards])

        return_cards_pre: List[POIStop] = []
        return_mode = profile.return_mode or profile.arrival_mode
        if return_mode:
            # Build the return cards once (anchored at time 0); we shift their
            # arrival_times forward later when we know the last day's actual
            # ending time. This avoids a duplicate Google Maps API round-trip.
            return_cards_pre = self._build_return_stops(profile, geo, hotel_info, 0)

        # Day-1 POIs start AFTER the last arrival card (including hotel check-in,
        # which is now pinned to >= hotel_checkin_hour). For days with no
        # arrival, fall back to the user's normal start_hour.
        day1_start_min = (self._minutes_of(arrival_cards[-1].arrival_time)
                          + arrival_cards[-1].duration_minutes + 30) if arrival_cards else profile.start_hour * 60
        # Last day's POIs must end by hotel_checkout_hour so the check-out
        # card (first of the return cards) lands at the standard hotel-checkout
        # time. If no return mode is set, the day uses its full window.
        last_day_end_cap = config.hotel_checkout_hour * 60 if return_mode else profile.end_hour * 60

        # --- 7. Build each day (LLM or fallback) with per-day clock overrides ---
        provider_used = (
            self.llm.provider
            if (use_llm_for_days and self.llm.available())
            else "fallback"
        )
        context = {
            "destination": geo["name"],
            "party_size": profile.party_size,
            "transport": ", ".join(profile.transports) or profile.transport,
            "budget": profile.budget,
            "total_days": profile.days,
            "day_hours": f"{profile.start_hour:02d}:00-{profile.end_hour:02d}:00",
            "arrival_mode": profile.arrival_mode,
            "arrival_from": profile.arrival_from,
        }
        days: List[DayPlan] = []
        last_idx = profile.days
        for i, bucket in enumerate(buckets[: profile.days], start=1):
            # Cooperative cancellation: bail out cleanly between days when
            # the caller's cancel_check fires. Already-emitted days remain
            # valid on the client side.
            if cancel_check is not None and cancel_check():
                raise CancelledError(f"Cancelled before day {i}")

            s_min = day1_start_min if i == 1 else profile.start_hour * 60
            e_min = last_day_end_cap if i == last_idx else profile.end_hour * 60
            # Tiny safety: keep at least an hour of window even if travel eats it.
            if e_min - s_min < 60:
                e_min = min(profile.end_hour * 60, s_min + 60)
            day = self._build_day(
                i, bucket, context, anchor, profile, provider_used, stage,
                start_min=s_min, end_min=e_min,
            )

            # Apply arrival/return cards on the same day they belong to BEFORE
            # emitting it, so what the client renders is the final shape - no
            # need to re-render later when "the rest arrives".
            if i == 1 and arrival_cards:
                day.stops = list(arrival_cards) + list(day.stops)
                if not day.summary or day.summary.startswith("Auto"):
                    day.summary = (f"Travel from {profile.arrival_from or 'origin'} to "
                                    f"{geo.get('name','your destination')}, then settle in.")
            if i == last_idx and return_cards_pre:
                tail = day.stops[-1] if day.stops else None
                # Anchor the FIRST return card (hotel check-out) to the
                # configured check-out hour. If the last POI somehow ran past
                # that, bump to after the POI so the schedule stays monotonic.
                anchor_min = config.hotel_checkout_hour * 60
                if tail:
                    tail_end = self._minutes_of(tail.arrival_time) + tail.duration_minutes + 15
                    anchor_min = max(anchor_min, tail_end)
                # Build a fresh copy of the return cards with offset arrival
                # times - we mutate in place below but only once per request.
                shifted: List[POIStop] = []
                for s in return_cards_pre:
                    s.arrival_time = self._format_clock(self._minutes_of(s.arrival_time) + anchor_min)
                    shifted.append(s)
                day.stops.extend(shifted)
                stage("return", mode=return_mode,
                      starts=shifted[0].arrival_time if shifted else "",
                      cards=[s.name for s in shifted])

            days.append(day)
            stage(f"day_{i}_ready", day_number=i, stop_count=len(day.stops))
            if on_day_complete is not None:
                try:
                    on_day_complete(day)
                except Exception as exc:  # noqa: BLE001
                    log.warning("on_day_complete callback raised: %s", exc)

        stage("done", day_count=len(days), provider=provider_used)
        return ItineraryResponse(
            destination=geo["name"], days=days, provider_used=provider_used,
            hotel=hotel_info, debug=debug,
        )

    def _pick_arrival_start(self, profile: TravelProfile) -> int:
        """
        Pick when day 1's arrival begins. For modes whose travel is long
        (driving + sea crossing, long-haul flight, etc.) we kick off as early
        as 04:00 so the day still has some POI time after the user arrives.
        For short hops we start an hour before the normal start_hour so the
        flow eases into the sightseeing window.
        """
        # We can't know exact duration until we compute the cards, but the
        # arrival_mode is enough for a coarse hint - it picks 04:00 for
        # driving/ferry (typically multi-hour) and start_hour-1 otherwise.
        mode = profile.arrival_mode
        if mode in ("driving", "ferry"):
            return 4 * 60
        if mode in ("flight", "train", "bus"):
            return max(5 * 60, profile.start_hour * 60 - 90)
        return profile.start_hour * 60

    # ================================================================== #
    # PIPELINE HELPERS
    # ================================================================== #
    def _resolve_anchor(self, profile: TravelProfile, geo: Dict):
        """
        Return (anchor, hotel_info). The anchor is the day's start/end point:
        the hotel coords if a hotel was given and resolved, else the destination
        center. hotel_info is {name, lat, lng} when a real hotel was resolved,
        else {} - the frontend uses it to start/end each day's route at the hotel.
        """
        if profile.hotel_name:
            try:
                hotel = self.maps.geocode(profile.hotel_name)
                anchor = {"lat": hotel["lat"], "lng": hotel["lng"]}
                return anchor, {"name": profile.hotel_name, "lat": hotel["lat"], "lng": hotel["lng"]}
            except GoogleMapsError:
                log.warning("Hotel geocode failed; using destination center as anchor.")
        return {"lat": geo["lat"], "lng": geo["lng"]}, {}

    # ------------------------------------------------------------------ #
    # Arrival / return logistics
    # ------------------------------------------------------------------ #
    # Per-mode metadata used for finding the right terminal on BOTH sides
    # (origin AND destination) and labelling the cards. Day-1 cards always
    # start at the origin so the user sees a real "Depart Surabaya" card,
    # not a hard-coded "drive in" pinned to the destination centroid.
    _ARRIVAL_MODES = {
        "flight": {
            "search": "international airport",
            "alt_search": "airport",
            "type": "airport",
            "speed_kmh": 750.0,       # incl. taxi/cruise/descent average over short hops
            "overhead_min": 150,      # check-in + security + boarding + deplane + bags
            "leg_mode": "flight",
        },
        "ferry": {
            "search": "ferry terminal",
            "alt_search": "ferry port",
            "type": "ferry_terminal",
            "speed_kmh": 35.0,
            "overhead_min": 90,
            "leg_mode": "ferry",
        },
        "train": {
            "search": "main train station",
            "alt_search": "train station",
            "type": "train_station",
            "speed_kmh": 80.0,
            "overhead_min": 60,
            "leg_mode": "train",
        },
        "bus": {
            "search": "main bus terminal",
            "alt_search": "bus terminal",
            "type": "bus_station",
            "speed_kmh": 60.0,
            "overhead_min": 60,
            "leg_mode": "bus",
        },
        "driving": {
            "search": "",
            "alt_search": "",
            "type": None,
            "speed_kmh": 70.0,        # rough average incl. rest stops
            "overhead_min": 0,
            "leg_mode": "driving",
        },
    }

    def _find_terminal(self, viewport: Dict, search: str, included: str,
                        alt_search: str = "", city: str = "") -> Optional[Dict]:
        """
        Locate the named terminal (airport/ferry/etc.) for a specific city.
        The Places API `locationBias` is a soft hint, so for popular global
        venues (e.g. Ngurah Rai in Bali) it surfaces them even when the
        viewport points elsewhere. We fix that by embedding the city name
        directly in the text query AND restricting results to the viewport.
        """
        if not search:
            return None
        queries = []
        for base in (search, alt_search):
            if not base:
                continue
            if city:
                queries.append(f"{base} in {city}")
            queries.append(base)
        for q in queries:
            try:
                results = self.maps.text_search(q, viewport, included_type=included, max_results=5)
            except GoogleMapsError as exc:
                log.warning("Terminal search %r failed: %s", q, exc)
                continue
            for r in results:
                if not self._inside_viewport(r, viewport):
                    continue
                return r
            # If none fit the viewport, accept the first hit when the query
            # carried the city name (it should already be city-specific).
            if results and city and (city.lower() in q.lower()):
                return results[0]
        return None

    @staticmethod
    def _inside_viewport(p: Dict, viewport: Dict) -> bool:
        """Strict check: does the place sit inside the supplied viewport rect?"""
        ne = viewport.get("northeast") or {}
        sw = viewport.get("southwest") or {}
        if not ne or not sw:
            return True  # no viewport given - don't filter
        lat = p.get("lat")
        lng = p.get("lng")
        if lat is None or lng is None:
            return False
        return (sw["lat"] <= lat <= ne["lat"]) and (sw["lng"] <= lng <= ne["lng"])

    def _format_clock(self, minutes: int) -> str:
        minutes = max(0, min(24 * 60 - 1, minutes))
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    def _estimate_leg_minutes(self, mode: str, a: Dict[str, float], b: Dict[str, float]) -> int:
        """
        Rough leg duration in minutes from origin coords to destination coords
        for an inter-city mode. Used only when the Routes API can't supply a
        real number (i.e. flights/ferries/trains/buses).
        """
        spec = self._ARRIVAL_MODES.get(mode) or {}
        speed = float(spec.get("speed_kmh") or 60.0)
        km = haversine_km(a, b)
        return int(round((km / speed) * 60 + float(spec.get("overhead_min") or 0)))

    def _hotel_checkin_stop(self, hotel_info: Dict, when: int) -> Optional[POIStop]:
        if not hotel_info:
            return None
        return POIStop(
            name=f"Check in at {hotel_info.get('name', 'hotel')}",
            place_id=hotel_info.get("place_id", ""),
            category_key="hotel",
            lat=float(hotel_info.get("lat", 0.0)),
            lng=float(hotel_info.get("lng", 0.0)),
            arrival_time=self._format_clock(when),
            duration_minutes=30,
            description="Drop bags, refresh, and head out for the day.",
            travel_mode="driving",
            source="arrival",
        )

    def _build_arrival_stops(
        self, profile: TravelProfile, geo: Dict, hotel_info: Dict, start_min: int
    ) -> List[POIStop]:
        """
        Day-1 arrival cards. Always starts at the ORIGIN city, ends at the
        hotel. Card sequence depends on mode:

          flight   -> depart-origin-airport -> arrive-destination-airport -> hotel
          train    -> depart-origin-station -> arrive-destination-station -> hotel
          bus      -> depart-origin-terminal -> arrive-destination-terminal -> hotel
          ferry    -> depart-origin-port -> arrive-destination-port -> hotel
          driving  -> depart-origin -> [ferry crossing if Routes says so] -> hotel

        Returns [] if arrival_mode is blank. The cards already carry their own
        clock times so the frontend just renders them in order.
        """
        mode = profile.arrival_mode
        if not mode or mode not in self._ARRIVAL_MODES:
            return []
        spec = self._ARRIVAL_MODES[mode]
        viewport = geo.get("viewport", {})

        # Origin geocode (needed for terminal search + ferry detection +
        # realistic durations + actual map markers at the origin city).
        origin_geo: Dict[str, Any] = {}
        if profile.arrival_from:
            try:
                origin_geo = self.maps.geocode(profile.arrival_from)
            except GoogleMapsError as exc:
                log.warning("Origin geocode failed: %s", exc)
        if not origin_geo:
            # Without an origin we can't truly "start at the origin" - bail out
            # so the frontend just shows the hotel as start (legacy behaviour).
            return []

        origin_point = {"lat": origin_geo["lat"], "lng": origin_geo["lng"]}
        dest_point = {"lat": geo["lat"], "lng": geo["lng"]}
        stops: List[POIStop] = []
        clock = start_min
        origin_name = origin_geo.get("name", profile.arrival_from)
        dest_name = geo.get("name", profile.destination)

        # ---- DRIVING: depart origin -> (ferry?) -> hotel ----
        if mode == "driving":
            route = self.maps.route_summary(origin_point, dest_point)
            total_min = int(route.get("duration_minutes") or 0)
            has_ferry = bool(route.get("has_ferry"))
            # Sanity floor if Routes returned nothing (e.g. quota/no road).
            if total_min <= 0:
                total_min = self._estimate_leg_minutes("driving", origin_point, dest_point)

            if has_ferry:
                # Split the drive: origin -> origin-side ferry, ferry crossing,
                # destination-side ferry -> hotel. The crossing duration is a
                # rough 60 min; the two land segments share the remainder.
                ferry_dest = self._find_terminal(
                    viewport, "ferry terminal", "ferry_terminal", city=dest_name,
                )
                ferry_origin = self._find_terminal(
                    origin_geo.get("viewport", {}), "ferry terminal", "ferry_terminal",
                    city=origin_name,
                )
                crossing_min = 60
                land_min = max(60, total_min - crossing_min)
                first_leg = land_min // 2
                second_leg = max(30, land_min - first_leg)

                stops.append(POIStop(
                    name=f"Depart {origin_name} by car",
                    place_id=origin_geo.get("place_id", ""),
                    category_key="transportation",
                    lat=origin_point["lat"], lng=origin_point["lng"],
                    arrival_time=self._format_clock(clock),
                    duration_minutes=first_leg,
                    description=f"Road trip from {origin_name} to the ferry terminal.",
                    travel_mode="driving", source="arrival",
                ))
                clock += first_leg + 15
                if ferry_origin:
                    stops.append(POIStop(
                        name=f"Ferry from {ferry_origin['name']}",
                        place_id=ferry_origin.get("place_id", ""),
                        category_key="transportation",
                        lat=ferry_origin["lat"], lng=ferry_origin["lng"],
                        arrival_time=self._format_clock(clock),
                        duration_minutes=crossing_min,
                        description=f"Board the ferry across to {dest_name}.",
                        travel_mode="ferry", source="arrival",
                    ))
                    clock += crossing_min + 15
                if ferry_dest:
                    stops.append(POIStop(
                        name=f"Arrive {ferry_dest['name']}",
                        place_id=ferry_dest.get("place_id", ""),
                        category_key="transportation",
                        lat=ferry_dest["lat"], lng=ferry_dest["lng"],
                        arrival_time=self._format_clock(clock),
                        duration_minutes=second_leg,
                        description=f"Drive the remaining stretch to your hotel.",
                        travel_mode="driving", source="arrival",
                    ))
                    clock += second_leg + 15
            else:
                stops.append(POIStop(
                    name=f"Depart {origin_name} by car",
                    place_id=origin_geo.get("place_id", ""),
                    category_key="transportation",
                    lat=origin_point["lat"], lng=origin_point["lng"],
                    arrival_time=self._format_clock(clock),
                    duration_minutes=total_min,
                    description=f"Road trip from {origin_name} to {dest_name}.",
                    travel_mode="driving", source="arrival",
                ))
                clock += total_min + 15

        # ---- FLIGHT / TRAIN / BUS / FERRY: depart-origin-terminal -> arrive-destination-terminal ----
        else:
            origin_terminal = self._find_terminal(
                origin_geo.get("viewport", {}),
                spec["search"], spec["type"], spec.get("alt_search", ""),
                city=origin_name,
            )
            dest_terminal = self._find_terminal(
                viewport, spec["search"], spec["type"], spec.get("alt_search", ""),
                city=dest_name,
            )
            # Coordinates fall back to the city centroid when a terminal can't
            # be located (e.g. small towns) so the map still has a real pin.
            depart_pt = origin_terminal or {"name": origin_name, "lat": origin_point["lat"],
                                            "lng": origin_point["lng"], "place_id": ""}
            arrive_pt = dest_terminal or {"name": dest_name, "lat": dest_point["lat"],
                                          "lng": dest_point["lng"], "place_id": ""}
            travel_min = self._estimate_leg_minutes(mode, origin_point, dest_point)

            # Depart card: overhead (check-in/security) at the origin terminal.
            overhead = int(spec.get("overhead_min") or 0)
            depart_desc = {
                "flight": f"Check in for your flight to {dest_name}.",
                "train":  f"Board your train to {dest_name}.",
                "bus":    f"Board your bus to {dest_name}.",
                "ferry":  f"Board your ferry to {dest_name}.",
            }[mode]
            stops.append(POIStop(
                name=f"Depart {origin_name} - {depart_pt['name']}",
                place_id=depart_pt.get("place_id", ""),
                category_key="transportation",
                lat=depart_pt["lat"], lng=depart_pt["lng"],
                arrival_time=self._format_clock(clock),
                duration_minutes=max(overhead, 30),
                description=depart_desc,
                travel_mode=spec["leg_mode"], source="arrival",
            ))
            clock += max(overhead, 30) + 15

            arrive_desc = {
                "flight": f"Arrive {dest_name} - clear immigration and grab your bags.",
                "train":  f"Arrive {dest_name} by train.",
                "bus":    f"Arrive {dest_name} by bus.",
                "ferry":  f"Arrive {dest_name} by ferry.",
            }[mode]
            stops.append(POIStop(
                name=f"Arrive {dest_name} - {arrive_pt['name']}",
                place_id=arrive_pt.get("place_id", ""),
                category_key="transportation",
                lat=arrive_pt["lat"], lng=arrive_pt["lng"],
                arrival_time=self._format_clock(clock),
                duration_minutes=max(travel_min, 30),
                description=arrive_desc,
                travel_mode=spec["leg_mode"], source="arrival",
            ))
            clock += max(travel_min, 30) + 15

        # Hotel check-in - never before the hotel's check-in hour. If arrival
        # ends before that, we surface the wait as "drop bags now, room is
        # ready from <checkin_hour>:00" via the description.
        checkin_min = max(clock, config.hotel_checkin_hour * 60)
        early = checkin_min > clock
        hotel_stop = self._hotel_checkin_stop(hotel_info, checkin_min)
        if hotel_stop:
            if early:
                hotel_stop.description = (
                    f"Drop bags at reception; rooms open from "
                    f"{config.hotel_checkin_hour:02d}:00."
                )
            stops.append(hotel_stop)
        return stops

    def _build_return_stops(
        self, profile: TravelProfile, geo: Dict, hotel_info: Dict, start_min: int
    ) -> List[POIStop]:
        """
        Last-day return cards. Hotel check-out -> destination-side terminal ->
        origin-side terminal (so the trip ends back at the origin city).
        For driving + ferry crossing, both ferry terminals are inserted.
        """
        mode = profile.return_mode or profile.arrival_mode
        if not mode or mode not in self._ARRIVAL_MODES:
            return []
        spec = self._ARRIVAL_MODES[mode]
        viewport = geo.get("viewport", {})
        target_name = profile.return_to or profile.arrival_from
        target_geo: Dict[str, Any] = {}
        if target_name:
            try:
                target_geo = self.maps.geocode(target_name)
            except GoogleMapsError as exc:
                log.warning("Return-to geocode failed: %s", exc)
        if not target_geo:
            return []

        target_point = {"lat": target_geo["lat"], "lng": target_geo["lng"]}
        dest_point = {"lat": geo["lat"], "lng": geo["lng"]}
        target_label = target_geo.get("name", target_name)
        dest_label = geo.get("name", profile.destination)
        stops: List[POIStop] = []
        clock = start_min

        if hotel_info:
            stops.append(POIStop(
                name=f"Check out of {hotel_info.get('name','hotel')}",
                place_id=hotel_info.get("place_id", ""),
                category_key="hotel",
                lat=float(hotel_info.get("lat", 0.0)),
                lng=float(hotel_info.get("lng", 0.0)),
                arrival_time=self._format_clock(clock),
                duration_minutes=30,
                description="Pack up and check out.",
                travel_mode="driving", source="return",
            ))
            clock += 30 + 15

        if mode == "driving":
            route = self.maps.route_summary(dest_point, target_point)
            total_min = int(route.get("duration_minutes") or 0) or \
                self._estimate_leg_minutes("driving", dest_point, target_point)
            has_ferry = bool(route.get("has_ferry"))
            if has_ferry:
                ferry_dest = self._find_terminal(
                    viewport, "ferry terminal", "ferry_terminal", city=dest_label,
                )
                ferry_target = self._find_terminal(
                    target_geo.get("viewport", {}), "ferry terminal", "ferry_terminal",
                    city=target_label,
                )
                crossing = 60
                land = max(60, total_min - crossing)
                first = land // 2
                second = max(30, land - first)
                if ferry_dest:
                    stops.append(POIStop(
                        name=f"Drive to {ferry_dest['name']}",
                        place_id=ferry_dest.get("place_id", ""),
                        category_key="transportation",
                        lat=ferry_dest["lat"], lng=ferry_dest["lng"],
                        arrival_time=self._format_clock(clock),
                        duration_minutes=first,
                        description=f"Head to the ferry to start the trip home.",
                        travel_mode="driving", source="return",
                    ))
                    clock += first + 15
                stops.append(POIStop(
                    name=f"Ferry crossing back to {target_label}",
                    place_id=ferry_target.get("place_id", "") if ferry_target else "",
                    category_key="transportation",
                    lat=(ferry_target["lat"] if ferry_target else dest_point["lat"]),
                    lng=(ferry_target["lng"] if ferry_target else dest_point["lng"]),
                    arrival_time=self._format_clock(clock),
                    duration_minutes=crossing,
                    description="Ferry back across.",
                    travel_mode="ferry", source="return",
                ))
                clock += crossing + 15
                stops.append(POIStop(
                    name=f"Arrive home in {target_label}",
                    place_id=target_geo.get("place_id", ""),
                    category_key="transportation",
                    lat=target_point["lat"], lng=target_point["lng"],
                    arrival_time=self._format_clock(clock),
                    duration_minutes=second,
                    description=f"Final drive into {target_label}.",
                    travel_mode="driving", source="return",
                ))
            else:
                stops.append(POIStop(
                    name=f"Drive home to {target_label}",
                    place_id=target_geo.get("place_id", ""),
                    category_key="transportation",
                    lat=target_point["lat"], lng=target_point["lng"],
                    arrival_time=self._format_clock(clock),
                    duration_minutes=total_min,
                    description=f"Road trip back to {target_label}.",
                    travel_mode="driving", source="return",
                ))
        else:
            dest_terminal = self._find_terminal(
                viewport, spec["search"], spec["type"], spec.get("alt_search", ""),
                city=dest_label,
            )
            target_terminal = self._find_terminal(
                target_geo.get("viewport", {}), spec["search"], spec["type"],
                spec.get("alt_search", ""), city=target_label,
            )
            depart_pt = dest_terminal or {"name": dest_label, "lat": dest_point["lat"],
                                          "lng": dest_point["lng"], "place_id": ""}
            arrive_pt = target_terminal or {"name": target_label, "lat": target_point["lat"],
                                            "lng": target_point["lng"], "place_id": ""}
            travel_min = self._estimate_leg_minutes(mode, dest_point, target_point)
            overhead = int(spec.get("overhead_min") or 0)
            stops.append(POIStop(
                name=f"Depart {dest_label} - {depart_pt['name']}",
                place_id=depart_pt.get("place_id", ""),
                category_key="transportation",
                lat=depart_pt["lat"], lng=depart_pt["lng"],
                arrival_time=self._format_clock(clock),
                duration_minutes=max(overhead, 30),
                description=f"Check in for the trip home to {target_label}.",
                travel_mode=spec["leg_mode"], source="return",
            ))
            clock += max(overhead, 30) + 15
            stops.append(POIStop(
                name=f"Arrive home - {arrive_pt['name']}",
                place_id=arrive_pt.get("place_id", ""),
                category_key="transportation",
                lat=arrive_pt["lat"], lng=arrive_pt["lng"],
                arrival_time=self._format_clock(clock),
                duration_minutes=max(travel_min, 30),
                description=f"Arrive back in {target_label}.",
                travel_mode=spec["leg_mode"], source="return",
            ))
        return stops

    def _arrival_total_minutes(self, stops: List[POIStop]) -> int:
        """Sum durations + 15 min buffers between cards. Used to size day 1."""
        if not stops:
            return 0
        total = sum(s.duration_minutes for s in stops)
        total += 15 * (len(stops) - 1)
        return total

    @staticmethod
    def _minutes_of(hhmm: str) -> int:
        if not hhmm or ":" not in hhmm:
            return 0
        try:
            h, m = hhmm.split(":", 1)
            return int(h) * 60 + int(m)
        except (TypeError, ValueError):
            return 0

    def _discover_candidates(self, profile, wanted, viewport) -> List[Dict]:
        """
        Text-search each wanted predetermined category AND each custom category
        the LLM profile generator produced. Custom categories search the same
        way (text + includedType) and stamp results with their own key + a
        synthetic slider value (their declared `confidence`) so they score
        through `_score` exactly like predetermined categories.
        """
        seen = set()
        out: List[Dict] = []
        for cat in wanted:
            term = f"{cat.search_terms[0]} in {profile.destination}"
            included = cat.places_types[0] if cat.places_types else None
            try:
                results = self.maps.text_search(term, viewport, included_type=included, max_results=10)
            except GoogleMapsError as exc:
                log.warning("Search failed for category %s: %s", cat.key, exc)
                continue
            for r in results:
                if not r.get("place_id") or r["place_id"] in seen:
                    continue
                if r.get("lat") is None or r.get("lng") is None:
                    continue
                seen.add(r["place_id"])
                r["category_key"] = cat.key
                out.append(r)
        # Custom (LLM-emitted) categories: search each term and tag results
        # with the custom key so the scheduler treats them as regular stops.
        for cc in profile.custom_categories or []:
            key = cc.get("key", "")
            search_terms = cc.get("search_terms") or []
            places_types = cc.get("places_types") or []
            confidence = float(cc.get("confidence", 0.7))
            included = places_types[0] if places_types else None
            for term in search_terms[:2]:               # cap to 2 terms per custom category
                q = f"{term} in {profile.destination}"
                try:
                    results = self.maps.text_search(q, viewport, included_type=included, max_results=8)
                except GoogleMapsError as exc:
                    log.warning("Search failed for custom category %s: %s", key, exc)
                    continue
                for r in results:
                    if not r.get("place_id") or r["place_id"] in seen:
                        continue
                    if r.get("lat") is None or r.get("lng") is None:
                        continue
                    seen.add(r["place_id"])
                    r["category_key"] = key
                    r["custom_confidence"] = confidence
                    out.append(r)
        return out

    def _discover_popular(self, profile, viewport, seen: set) -> List[Dict]:
        """
        Backfill pool: the destination's generally-popular places, used to fill
        days when the user's chosen interests don't yield enough POIs. These get
        a neutral category so scoring leans on rating + popularity.
        """
        out: List[Dict] = []
        queries = [
            ("top tourist attractions", "tourist_attraction"),
            ("things to do", "tourist_attraction"),
            ("best restaurants", "restaurant"),
        ]
        for term, included in queries:
            try:
                results = self.maps.text_search(
                    f"{term} in {profile.destination}", viewport,
                    included_type=included, max_results=10,
                )
            except GoogleMapsError as exc:
                log.warning("Popular search failed (%s): %s", term, exc)
                continue
            for r in results:
                pid = r.get("place_id")
                if not pid or pid in seen or r.get("lat") is None:
                    continue
                seen.add(pid)
                # Map to a sensible category for duration/period scheduling.
                r["category_key"] = "food_and_drink" if included == "restaurant" else "sights_and_landmarks"
                r["is_backfill"] = True
                out.append(r)
        return out

    def _filter_to_anchor_component(self, candidates: List[Dict], anchor: Dict) -> List[Dict]:
        """
        Drop candidates that aren't road-accessible from `anchor`. The pure
        distance/connectivity heuristic is unreliable around archipelagos
        (Bali->Nusa Penida is a ~20-25 km sea gap, similar to internal Bali
        POI spacing). Instead we tier:

          - haversine <= near_km  -> keep (clearly same landmass / drivable)
          - haversine >  far_km   -> drop (too far for a day trip regardless)
          - in-between            -> ask Routes API once per ~rounded coord:
                                     has_ferry=True or no route -> drop

        Results are cached per ~1 km grid cell so a cluster of Nusa Penida
        POIs costs one API call, not N.
        """
        if not candidates:
            return candidates
        near_km = config.mainland_link_km
        far_km = config.accessibility_far_km
        kept: List[Dict] = []
        dropped_far = 0
        dropped_ferry = 0
        cache: Dict[tuple, bool] = {}
        for c in candidates:
            d = haversine_km(anchor, c)
            if d <= near_km:
                kept.append(c)
                continue
            if d > far_km:
                log.info("Accessibility: dropping %r at %.1f km (beyond far_km=%s)",
                         c.get("name", "?"), d, far_km)
                dropped_far += 1
                continue
            # Ambiguous range - Routes API decides. Cache at ~1 km granularity.
            key = (round(c["lat"], 2), round(c["lng"], 2))
            if key not in cache:
                try:
                    summary = self.maps.route_summary(
                        anchor, {"lat": c["lat"], "lng": c["lng"]},
                    )
                    has_ferry = bool(summary.get("has_ferry"))
                    duration = int(summary.get("duration_minutes") or 0)
                    cache[key] = (not has_ferry) and duration > 0
                except Exception as exc:  # noqa: BLE001
                    log.warning("Routes API check failed for %r: %s",
                                c.get("name", "?"), exc)
                    # On failure, be conservative: keep close ones, drop far.
                    cache[key] = d <= near_km * 1.2
            if cache[key]:
                kept.append(c)
            else:
                log.info("Accessibility: dropping %r at %.1f km (ferry / no road route)",
                         c.get("name", "?"), d)
                dropped_ferry += 1
        if dropped_ferry or dropped_far:
            log.info("Accessibility: kept %d/%d (dropped %d ferry, %d too-far)",
                     len(kept), len(candidates), dropped_ferry, dropped_far)
        return kept

    def _enrich_route_with_waypoints(
        self, bucket: List[Dict], anchor: Dict, profile: TravelProfile
    ) -> List[Dict]:
        """
        For long-drive days, discover food + attraction POIs along the
        corridor between the anchor (hotel) and the bucket centroid. Without
        this, a day whose only candidate sits 80 km away ends up as
        "drive 3h -> visit 1h -> drive 3h" with no lunch / dinner / scenery.

        Triggers only when haversine(anchor, centroid) >= trigger_km. Samples
        the straight line at 2-3 fractional points (33/66 or 25/50/75 for
        very long drives), runs two text searches per point (restaurants +
        attractions) inside a small viewport, and adds the top scoring hits
        to the bucket. The accessibility filter has already run, so any
        added POI sits on the same landmass.
        """
        if not bucket:
            return bucket
        centroid = {
            "lat": sum(p["lat"] for p in bucket) / len(bucket),
            "lng": sum(p["lng"] for p in bucket) / len(bucket),
        }
        d = haversine_km(anchor, centroid)
        if d < config.route_enrich_trigger_km:
            return bucket
        seen = {p["place_id"] for p in bucket}
        added: List[Dict] = []
        # Longer drives benefit from one extra sample point (~25/50/75).
        fracs = [0.25, 0.5, 0.75] if d >= 55 else [0.33, 0.66]
        radius_km = config.route_enrich_corridor_km
        for frac in fracs:
            sample = {
                "lat": anchor["lat"] + (centroid["lat"] - anchor["lat"]) * frac,
                "lng": anchor["lng"] + (centroid["lng"] - anchor["lng"]) * frac,
            }
            viewport = self._viewport_around(sample, radius_km)
            searches = [
                ("local restaurants",   "restaurant",        "food_and_drink"),
                ("tourist attractions", "tourist_attraction","sights_and_landmarks"),
            ]
            for query, included, category in searches:
                try:
                    results = self.maps.text_search(
                        query, viewport, included_type=included, max_results=4,
                    )
                except GoogleMapsError as exc:
                    log.warning("Route enrich search %r failed: %s", query, exc)
                    continue
                for r in results:
                    pid = r.get("place_id")
                    if not pid or pid in seen:
                        continue
                    if r.get("lat") is None or r.get("lng") is None:
                        continue
                    seen.add(pid)
                    r["category_key"] = category
                    r["score"] = self._score(r, profile)
                    r["is_waypoint"] = True
                    added.append(r)
        # Keep variety: alternate food / sights when picking the top hits.
        food   = sorted([p for p in added if p["category_key"] == "food_and_drink"],
                        key=lambda p: p.get("score", 0), reverse=True)
        sights = sorted([p for p in added if p["category_key"] != "food_and_drink"],
                        key=lambda p: p.get("score", 0), reverse=True)
        interleaved: List[Dict] = []
        for i in range(max(len(food), len(sights))):
            if i < len(food):   interleaved.append(food[i])
            if i < len(sights): interleaved.append(sights[i])
        return bucket + interleaved[: max(4, len(fracs) * 2)]

    @staticmethod
    def _viewport_around(point: Dict, radius_km: float) -> Dict:
        """Build a viewport rectangle ~2*radius_km wide around the point."""
        dlat = radius_km / 111.0
        cos_lat = math.cos(math.radians(point["lat"])) or 0.01
        dlng = radius_km / (111.0 * cos_lat)
        return {
            "northeast": {"lat": point["lat"] + dlat, "lng": point["lng"] + dlng},
            "southwest": {"lat": point["lat"] - dlat, "lng": point["lng"] - dlng},
        }

    def _fill_days(self, buckets: List[List[Dict]], leftovers: List[Dict], per_day: int) -> List[List[Dict]]:
        """
        Top up any day with fewer than `per_day` stops using nearest leftovers,
        but ONLY those within `max_day_radius_km` of the bucket centroid. Days
        without a nearby candidate stay shorter rather than tearing across town.
        """
        radius = config.max_day_radius_km
        pool = list(leftovers)
        for bucket in buckets:
            if not bucket:
                continue
            centroid = {
                "lat": sum(p["lat"] for p in bucket) / len(bucket),
                "lng": sum(p["lng"] for p in bucket) / len(bucket),
            }
            while len(bucket) < per_day:
                in_radius = [p for p in pool if haversine_km(centroid, p) <= radius]
                if not in_radius:
                    break
                nxt = min(in_radius, key=lambda p: haversine_km(centroid, p))
                bucket.append(nxt)
                pool.remove(nxt)
                # Update centroid as we add stops so successive picks stay tight.
                centroid = {
                    "lat": sum(p["lat"] for p in bucket) / len(bucket),
                    "lng": sum(p["lng"] for p in bucket) / len(bucket),
                }
        return buckets

    # ------------------------------------------------------------------ #
    # Stage-2 optimization (Google Research "Optimizing LLM-based trip
    # planning"): start from the clustered days as the initial plan, then do
    # local-search swaps/moves between days to maximize a global objective.
    # The objective rewards the preference score of stops that actually fit a
    # day's schedule and penalizes intra-day travel (compactness), which is
    # what fixes awkward, spread-out days.
    # ------------------------------------------------------------------ #
    _W_TRAVEL = 0.03      # km penalty weight (tune vs preference scores ~0..1)
    _W_RADIUS = 0.10      # extra penalty per km that a stop sits outside max_day_radius_km

    def _day_quality(self, bucket: List[Dict], anchor: Dict, profile: TravelProfile) -> float:
        """
        Quality of a day = preference of stops that FIT
                         - travel penalty
                         - radius penalty for stops far from the day's centroid.
        The radius penalty is what stops the optimizer from swapping in a
        high-score-but-far-away stop and stretching the day across the city.
        """
        stops = self._assign_schedule(bucket, anchor, profile)
        id_score = {c["place_id"]: c.get("score", 0.0) for c in bucket}
        pref = sum(id_score.get(s.place_id, 0.0) for s in stops)
        travel = 0.0
        for a, b in zip(stops, stops[1:]):
            travel += haversine_km({"lat": a.lat, "lng": a.lng}, {"lat": b.lat, "lng": b.lng})
        radius_penalty = 0.0
        if bucket:
            centroid = {
                "lat": sum(p["lat"] for p in bucket) / len(bucket),
                "lng": sum(p["lng"] for p in bucket) / len(bucket),
            }
            r_max = config.max_day_radius_km
            for p in bucket:
                d = haversine_km(centroid, p)
                if d > r_max:
                    radius_penalty += (d - r_max)
        return pref - self._W_TRAVEL * travel - self._W_RADIUS * radius_penalty

    def _optimize_assignment(self, buckets: List[List[Dict]], anchor: Dict,
                             profile: TravelProfile, max_iters: int = 6) -> List[List[Dict]]:
        """Local search: move/swap stops between days while it improves the total."""
        buckets = [list(b) for b in buckets]
        scores = [self._day_quality(b, anchor, profile) for b in buckets]

        for _ in range(max_iters):
            improved = False
            for i in range(len(buckets)):
                for j in range(len(buckets)):
                    if i == j:
                        continue
                    # try moving each stop from day i to day j
                    for a in list(buckets[i]):
                        if a not in buckets[i]:
                            continue
                        base = scores[i] + scores[j]
                        buckets[i].remove(a); buckets[j].append(a)
                        si = self._day_quality(buckets[i], anchor, profile)
                        sj = self._day_quality(buckets[j], anchor, profile)
                        if si + sj > base + 1e-9:
                            scores[i], scores[j] = si, sj
                            improved = True
                        else:
                            buckets[j].remove(a); buckets[i].append(a)
                    # try swapping a stop in i with a stop in j
                    swapped = True
                    while swapped:
                        swapped = False
                        for a in list(buckets[i]):
                            for b in list(buckets[j]):
                                base = scores[i] + scores[j]
                                buckets[i].remove(a); buckets[j].remove(b)
                                buckets[i].append(b); buckets[j].append(a)
                                si = self._day_quality(buckets[i], anchor, profile)
                                sj = self._day_quality(buckets[j], anchor, profile)
                                if si + sj > base + 1e-9:
                                    scores[i], scores[j] = si, sj
                                    improved = True; swapped = True
                                    break  # state changed - restart swap scan
                                else:
                                    buckets[i].remove(b); buckets[j].remove(a)
                                    buckets[i].append(a); buckets[j].append(b)
                            if swapped:
                                break
            if not improved:
                break
        return buckets

    def _score(self, c: Dict, profile: TravelProfile) -> float:
        # Custom categories carry their own confidence (set by the LLM profile
        # generator) since they are not in TravelProfile.sliders.
        slider = profile.slider_for(c.get("category_key", ""))
        if not slider and "custom_confidence" in c:
            slider = float(c.get("custom_confidence") or 0.0)
        rating = float(c.get("rating") or 0.0) / 5.0
        reviews = float(c.get("user_ratings") or 0)
        popularity = math.log(reviews + 1) / math.log(100000)
        popularity = min(popularity, 1.0)
        return (
            config.weight_slider * slider
            + config.weight_rating * rating
            + config.weight_popularity * popularity
        )

    def _bucket_distance(self, bucket: List[Dict], anchor: Dict[str, float]) -> float:
        from app.services.clustering import haversine_km
        if not bucket:
            return float("inf")
        c = {
            "lat": sum(p["lat"] for p in bucket) / len(bucket),
            "lng": sum(p["lng"] for p in bucket) / len(bucket),
        }
        return haversine_km(anchor, c)

    def _build_day(self, day_no, bucket, context, anchor, profile, provider_used, stage,
                    start_min: Optional[int] = None, end_min: Optional[int] = None) -> DayPlan:
        """Try the LLM; on any problem, fall back to a deterministic plan.
        The bucket is pre-ordered by 2-opt so the candidates handed to the
        LLM carry an `order_hint` that already reflects the optimal road
        sequence - the prompt then tells the model to preserve it."""
        ordered = self._two_opt(bucket, anchor)
        if provider_used != "fallback":
            try:
                plan = self.llm.generate_day_plan(day_no, context, ordered)
                return self._day_from_llm(day_no, plan, bucket, anchor, profile,
                                            start_min=start_min, end_min=end_min)
            except LLMError as exc:
                stage(f"day{day_no}_llm_error", error=str(exc))
                if not config.allow_fallback:
                    raise
                log.warning("Day %d LLM failed; using deterministic fallback.", day_no)
        return self._day_fallback(day_no, ordered, anchor, profile,
                                    start_min=start_min, end_min=end_min)

    # ------------------------------------------------------------------ #
    # Scheduling: decides ORDER (time of day), DURATION, and TRANSPORT.
    # ------------------------------------------------------------------ #
    @staticmethod
    def _slots_for_window(profile: TravelProfile) -> int:
        """How many stops a day's hour range can hold (~2h per stop incl travel)."""
        window_min = (profile.end_hour - profile.start_hour) * 60
        slots = max(1, window_min // 120)
        # Respect the configured ceiling but allow the window to grow the day.
        return max(config.stops_per_day, slots)

    # Average travel speed (km/h) per intra-day mode. Numbers reflect *real*
    # city travel with stops, parking, and waits - not raw vehicle top speeds.
    _INTRACITY_SPEED_KMH: Dict[str, float] = {
        "walking":   4.5,
        "bicycling": 12.0,
        "driving":   25.0,    # dense city / island traffic (Bali, Bangkok, etc.)
        "train":     30.0,    # incl. walk-to-station + wait
        "bus":       18.0,    # incl. waits + stops
        "transit":   22.0,
    }
    _LEG_OVERHEAD_MIN = 8     # parking, walk-from-park, find-the-entrance

    def _intracity_leg_minutes(self, mode: str, frm: Dict, to: Dict) -> int:
        """Estimate the travel time between two POIs in the same city."""
        km = haversine_km(frm, to)
        road_km = km * config.road_factor
        speed = self._INTRACITY_SPEED_KMH.get(mode, 25.0)
        return max(5, int(round((road_km / speed) * 60 + self._LEG_OVERHEAD_MIN)))

    # Categories treated as DEDICATED meal candidates (lunch + dinner). Cafes
    # are deliberately NOT here - they're snack/coffee POIs that the user
    # often picks as sightseeing interests, and pulling them out of the main
    # route as "food" displaces real restaurants from the meal pool.
    _MEAL_CATEGORIES = {"food_and_drink", "sit_down_dining", "fast_food"}

    # ------------------------------------------------------------------ #
    # 2-opt TSP for the day's route.
    # ------------------------------------------------------------------ #
    # The previous "NN order + sort by period" approach destroyed any
    # geographic continuity: a morning POI in the north and an afternoon POI
    # in the south got scheduled adjacent to each other because they fell in
    # different periods, producing zigzag routes. 2-opt minimises the actual
    # round-trip distance from the anchor and back, which guarantees a
    # single-direction tour. Period preferences are then enforced as soft
    # constraints (PERIOD_EARLIEST_HOUR) while walking the optimised route.
    # ------------------------------------------------------------------ #

    def _two_opt(self, route: List[Dict], anchor: Dict, max_iters: int = 80) -> List[Dict]:
        """
        Classical 2-opt on a small route (<=10 stops). Treats the tour as a
        closed loop (anchor -> route -> anchor) so the optimisation accounts
        for the return leg too. Reverses route slices while it improves the
        total tour distance, with an iteration cap for safety.
        """
        if len(route) < 3:
            return list(route)

        def tour_distance(rt: List[Dict]) -> float:
            d = haversine_km(anchor, rt[0])
            for a, b in zip(rt, rt[1:]):
                d += haversine_km(a, b)
            d += haversine_km(rt[-1], anchor)
            return d

        best = list(route)
        best_d = tour_distance(best)
        for _ in range(max_iters):
            improved = False
            for i in range(len(best) - 1):
                for j in range(i + 1, len(best)):
                    if j - i == 1 and i == 0 and j == len(best) - 1:
                        continue  # full reverse - identical tour
                    candidate = best[:i] + best[i:j + 1][::-1] + best[j + 1:]
                    d = tour_distance(candidate)
                    if d < best_d - 0.01:
                        best, best_d = candidate, d
                        improved = True
            if not improved:
                break
        return best

    def _assign_schedule(self, places: List[Dict], anchor: Dict, profile: TravelProfile,
                          start_min: Optional[int] = None, end_min: Optional[int] = None) -> List[POIStop]:
        """
        Turn a day's places into timed stops within the user's HOUR RANGE:

          1. SELECT stops by score with light per-category diversity.
          2. ROUTE: 2-opt the non-food stops starting from the anchor so the
             day follows a single geographic direction (no west->east->west).
          3. WALK the route forward in time. At each step, if the clock has
             reached the lunch (config.lunch_hour:30) or dinner
             (config.dinner_hour:00) anchor and we have not yet eaten, pick
             the food candidate GEOGRAPHICALLY CLOSEST to the current
             position - keeping meals on-route rather than dragging the
             schedule to a pre-picked food place.
          4. PERIOD preferences: each stop's clock is bumped to its category's
             PERIOD_EARLIEST_HOUR (so nightlife never lands at 11:00) but the
             route order is never re-sorted by period.
          5. DURATION + per-leg travel are computed exactly as before
             (category default duration; haversine x road_factor / mode speed
             for travel; transport mode chosen per-leg by distance).
        """
        n = self._slots_for_window(profile)
        selected = self._select_diverse(places, n)

        # Split: route is built over non-food stops; food is inserted on the
        # fly at meal times based on proximity, so the route never detours
        # to a pre-picked restaurant.
        food_pool: List[Dict] = [p for p in selected if p.get("category_key") in self._MEAL_CATEGORIES]
        main_pool: List[Dict] = [p for p in selected if p.get("category_key") not in self._MEAL_CATEGORIES]

        # If `selected` didn't include enough food (the diversity cap can
        # squeeze food out on a sights-heavy day), pull the highest-scored
        # food from the wider `places` pool as a fallback meal candidate.
        if len(food_pool) < 2:
            picked_ids = {p["place_id"] for p in food_pool}
            extras = sorted(
                [p for p in places
                 if p.get("category_key") in self._MEAL_CATEGORIES
                 and p["place_id"] not in picked_ids],
                key=lambda p: p.get("score", 0.0), reverse=True,
            )
            food_pool.extend(extras[: 2 - len(food_pool)])

        # 2-opt geographic route. NO period sort - that was the zigzag bug.
        route = self._two_opt(main_pool, anchor)

        start = profile.start_hour * 60 if start_min is None else start_min
        end   = profile.end_hour   * 60 if end_min   is None else end_min
        modes = profile.transports or [profile.transport or "driving"]

        LUNCH_ANCHOR  = config.lunch_hour  * 60 + 30   # 12:30 by default
        DINNER_ANCHOR = config.dinner_hour * 60        # 18:00 by default

        stops: List[POIStop] = []
        state = {"clock": start, "prev": anchor,
                 "lunch_done": False, "dinner_done": False}

        def make_stop(c: Dict, mode: str, leg_min: int, arrival_min: int) -> POIStop:
            cat = c.get("category_key", "")
            dur = duration_for(cat, int(c.get("avg_visit_duration") or 0))
            return POIStop(
                name=c["name"], place_id=c["place_id"], category_key=cat,
                lat=c["lat"], lng=c["lng"],
                arrival_time=self._format_clock(arrival_min),
                duration_minutes=dur,
                description=c.get("description") or f"Visit {c['name']}.",
                rating=float(c.get("rating") or 0.0),
                travel_mode=mode, travel_minutes=leg_min, source="generated",
            )

        def schedule_one(c: Dict, target_min: Optional[int] = None) -> bool:
            """Place `c` on the schedule at >= target_min and >= its period
            earliest. Returns True if it fit, False if the day's full."""
            cat = c.get("category_key", "")
            period = period_for(cat)
            earliest = min(PERIOD_EARLIEST_HOUR.get(period, profile.start_hour) * 60, end)
            mode = self._transport_leg(modes, state["prev"], c)
            leg = self._intracity_leg_minutes(mode, state["prev"], c)
            arrival = state["clock"] + leg
            if target_min is not None:
                arrival = max(arrival, target_min)
            arrival = max(arrival, earliest)
            dur = duration_for(cat, int(c.get("avg_visit_duration") or 0))
            if arrival + dur > end:
                return False
            stops.append(make_stop(c, mode, leg, arrival))
            state["clock"] = arrival + dur
            state["prev"]  = c
            return True

        def insert_meal_near_prev(target_min: int) -> bool:
            """Find the food candidate closest to the current `prev` (geographic
            opportunism), and schedule it. This keeps the day's path tight
            instead of detouring to a high-scoring-but-far restaurant."""
            if not food_pool:
                return False
            # Prefer sit-down for dinner if the slot allows.
            prefer_sit_down = (target_min >= DINNER_ANCHOR)
            candidates = list(food_pool)
            candidates.sort(key=lambda f: (
                # Lower is better. We add a small penalty when sit-down is
                # preferred but the candidate is a cafe/fast-food (so the
                # nearest sit-down wins ties).
                haversine_km(state["prev"], f)
                + (0.0 if (prefer_sit_down and f.get("category_key")
                                                 in ("sit_down_dining", "food_and_drink"))
                        else (0.5 if prefer_sit_down else 0.0))
            ))
            for food in candidates:
                if schedule_one(food, target_min=target_min):
                    food_pool.remove(food)
                    return True
            return False

        # Walk the optimised route. At each step, decide whether a meal
        # should land first; either way, then place the route stop.
        # The trigger uses the stop's POST-PERIOD-BUMP arrival (not just
        # `clock + leg`) so a period-3 shopping POI that gets pushed from
        # 10:50 to 13:00 by PERIOD_EARLIEST_HOUR still fires lunch first.
        # After each meal insertion we recompute, because state.prev moved.
        for stop in route:
            while True:
                mode_probe = self._transport_leg(modes, state["prev"], stop)
                leg_probe = self._intracity_leg_minutes(mode_probe, state["prev"], stop)
                period = period_for(stop.get("category_key", ""))
                earliest = min(PERIOD_EARLIEST_HOUR.get(period, profile.start_hour) * 60, end)
                arrival_if_scheduled = max(state["clock"] + leg_probe, earliest)
                if not state["lunch_done"] and arrival_if_scheduled >= LUNCH_ANCHOR:
                    inserted = insert_meal_near_prev(LUNCH_ANCHOR)
                    state["lunch_done"] = True
                    if inserted:
                        continue
                if not state["dinner_done"] and arrival_if_scheduled >= DINNER_ANCHOR:
                    inserted = insert_meal_near_prev(DINNER_ANCHOR)
                    state["dinner_done"] = True
                    if inserted:
                        continue
                break
            schedule_one(stop)

        # Final pass: insert meals if the clock never crossed the anchor.
        if not state["lunch_done"]:
            insert_meal_near_prev(LUNCH_ANCHOR)
            state["lunch_done"] = True
        if not state["dinner_done"]:
            insert_meal_near_prev(DINNER_ANCHOR)

        return stops

    @staticmethod
    def _select_diverse(places: List[Dict], n: int) -> List[Dict]:
        """Top-n by score, but cap how many can come from one category."""
        ranked = sorted(places, key=lambda p: p.get("score", 0), reverse=True)
        cap = max(2, (n + 1) // 2)          # at most ~half a day from one category
        chosen, counts = [], {}
        for p in ranked:
            cat = p.get("category_key", "")
            if counts.get(cat, 0) < cap:
                chosen.append(p)
                counts[cat] = counts.get(cat, 0) + 1
            if len(chosen) >= n:
                return chosen
        # Not enough variety - fill remaining slots ignoring the cap.
        for p in ranked:
            if p not in chosen:
                chosen.append(p)
            if len(chosen) >= n:
                break
        return chosen

    @staticmethod
    def _transport_leg(allowed: List[str], frm: Dict, to: Dict) -> str:
        """
        Pick a transport mode for one leg from the user's allowed modes, by
        distance. Short legs prefer walking/cycling; longer legs prefer
        train/bus/driving. There is also a HARD realism override: a leg that is
        far is never assigned walking/cycling even if those are the only modes
        the user picked - we fall back to driving, because walking 30 km is not
        a real itinerary.
        """
        dist = haversine_km(frm, to)
        a = set(allowed or [])
        # Preferred picks within sensible distance bands.
        if dist <= 1.5 and "walking" in a:
            return "walking"
        if dist <= 5.0 and "bicycling" in a:
            return "bicycling"
        for transit in ("train", "bus", "transit"):
            if transit in a:
                return transit
        if "driving" in a:
            return "driving"
        # Only non-motorized modes were selected: honor them up to a realistic
        # cap, otherwise override to driving.
        if "bicycling" in a and dist <= 20.0:
            return "bicycling"
        if "walking" in a and dist <= 8.0:
            return "walking"
        return "driving"   # realism override - too far to walk/cycle

    def _day_from_llm(self, day_no, plan: Dict, bucket: List[Dict], anchor, profile,
                       start_min: Optional[int] = None, end_min: Optional[int] = None) -> DayPlan:
        """Map the LLM's chosen stops back onto real data, then time them here."""
        by_id = {c["place_id"]: c for c in bucket}
        chosen = []
        for s in plan.get("stops", []):
            base = by_id.get(s.get("place_id"))
            if not base:
                continue
            if s.get("description"):
                base = {**base, "description": s["description"]}
            chosen.append(base)
        if not chosen:                       # LLM returned nothing usable
            chosen = bucket
        return DayPlan(
            day_number=day_no,
            title=plan.get("title", f"Day {day_no}"),
            summary=plan.get("summary", ""),
            stops=self._assign_schedule(chosen, anchor, profile,
                                          start_min=start_min, end_min=end_min),
        )

    def _day_fallback(self, day_no, ordered: List[Dict], anchor, profile,
                       start_min: Optional[int] = None, end_min: Optional[int] = None) -> DayPlan:
        """Deterministic plan: time-of-day order + category durations."""
        return DayPlan(
            day_number=day_no,
            title=f"Day {day_no}",
            summary="Auto-generated day (no LLM; rules-based scheduling).",
            stops=self._assign_schedule(ordered, anchor, profile,
                                          start_min=start_min, end_min=end_min),
        )
