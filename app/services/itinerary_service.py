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
from typing import Any, Dict, List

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


class ItineraryService:
    def __init__(self, maps: GoogleMapsService = None, llm: LLMService = None):
        self.maps = maps or GoogleMapsService()
        self.llm = llm or LLMService()

    # ================================================================== #
    # PUBLIC ENTRY POINT
    # ================================================================== #
    def generate(self, req: GenerateItineraryRequest) -> ItineraryResponse:
        profile = req.profile
        debug: Dict[str, Any] = {"stages": []}

        def stage(name: str, **info):
            debug["stages"].append({"stage": name, **info})
            log.info("STAGE %s | %s", name, info)

        # --- 1. Geocode destination ---
        geo = self.maps.geocode(profile.destination)
        viewport = geo.get("viewport", {})
        anchor, hotel_info = self._resolve_anchor(profile, geo)
        stage("geocode", destination=geo["name"], anchor=anchor)

        # --- 2. Wanted categories ---
        wanted = profile.wanted_categories(config.slider_threshold)[: config.candidate_categories]
        stage("categories", wanted=[c.key for c in wanted])
        if not wanted:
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

        # --- 6. Build each day (LLM or fallback) ---
        provider_used = self.llm.provider if self.llm.available() else "fallback"
        context = {
            "destination": geo["name"],
            "party_size": profile.party_size,
            "transport": ", ".join(profile.transports) or profile.transport,
            "budget": profile.budget,
            "total_days": profile.days,
            "day_hours": f"{profile.start_hour:02d}:00-{profile.end_hour:02d}:00",
        }
        days: List[DayPlan] = []
        for i, bucket in enumerate(buckets[: profile.days], start=1):
            day = self._build_day(i, bucket, context, anchor, profile, provider_used, stage)
            days.append(day)

        stage("done", day_count=len(days), provider=provider_used)
        return ItineraryResponse(
            destination=geo["name"], days=days, provider_used=provider_used,
            hotel=hotel_info, debug=debug,
        )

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

    def _discover_candidates(self, profile, wanted, viewport) -> List[Dict]:
        """Text-search each wanted category; tag results with their category key."""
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

    def _fill_days(self, buckets: List[List[Dict]], leftovers: List[Dict], per_day: int) -> List[List[Dict]]:
        """Top up any day with fewer than `per_day` stops using nearest leftovers."""
        pool = list(leftovers)
        for bucket in buckets:
            if not bucket:
                continue
            centroid = {
                "lat": sum(p["lat"] for p in bucket) / len(bucket),
                "lng": sum(p["lng"] for p in bucket) / len(bucket),
            }
            while len(bucket) < per_day and pool:
                nxt = min(pool, key=lambda p: haversine_km(centroid, p))
                bucket.append(nxt)
                pool.remove(nxt)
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

    def _day_quality(self, bucket: List[Dict], anchor: Dict, profile: TravelProfile) -> float:
        """Quality of a day = preference of stops that FIT - travel penalty."""
        stops = self._assign_schedule(bucket, anchor, profile)
        id_score = {c["place_id"]: c.get("score", 0.0) for c in bucket}
        pref = sum(id_score.get(s.place_id, 0.0) for s in stops)
        travel = 0.0
        for a, b in zip(stops, stops[1:]):
            travel += haversine_km({"lat": a.lat, "lng": a.lng}, {"lat": b.lat, "lng": b.lng})
        return pref - self._W_TRAVEL * travel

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
        slider = profile.slider_for(c.get("category_key", ""))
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

    def _build_day(self, day_no, bucket, context, anchor, profile, provider_used, stage) -> DayPlan:
        """Try the LLM; on any problem, fall back to a deterministic plan."""
        ordered = nearest_neighbour_order(bucket, anchor)
        if provider_used != "fallback":
            try:
                plan = self.llm.generate_day_plan(day_no, context, ordered)
                return self._day_from_llm(day_no, plan, bucket, anchor, profile)
            except LLMError as exc:
                stage(f"day{day_no}_llm_error", error=str(exc))
                if not config.allow_fallback:
                    raise
                log.warning("Day %d LLM failed; using deterministic fallback.", day_no)
        return self._day_fallback(day_no, ordered, anchor, profile)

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

    def _assign_schedule(self, places: List[Dict], anchor: Dict, profile: TravelProfile) -> List[POIStop]:
        """
        Turn a day's places into timed stops within the user's HOUR RANGE:
          * SELECT stops by score (priority) with light per-category diversity,
            so one interest can't fill the whole day;
          * ORDER by preferred period of day (morning -> evening), so e.g.
            nightlife lands in the evening, not at 11:00;
          * within a period keep nearest-neighbour order (geographic sanity);
          * fill the day from start_hour, stopping once end_hour is reached, so a
            longer window naturally produces a fuller day (incl. dinner/evening);
          * DURATION comes from the category (or curated avg_visit_duration);
          * each leg's TRANSPORT is chosen from the user's selected modes, by leg
            distance (short -> walk/bike, long -> train/bus/drive).
        """
        n = self._slots_for_window(profile)
        selected = self._select_diverse(places, n)
        # Order: nearest-neighbour for geographic sanity, then STABLE-sort by
        # period so morning stops come first and evening stops come last.
        nn = nearest_neighbour_order(selected, anchor)
        nn.sort(key=lambda p: period_for(p.get("category_key", "")))

        start = profile.start_hour * 60
        end = profile.end_hour * 60
        modes = profile.transports or [profile.transport or "driving"]

        stops: List[POIStop] = []
        clock = start
        prev = anchor
        for c in nn:
            cat = c.get("category_key", "")
            period = period_for(cat)
            # Anchor evening categories to their earliest hour, but never past
            # the user's end_hour.
            earliest = min(PERIOD_EARLIEST_HOUR.get(period, profile.start_hour) * 60, end)
            if clock < earliest:
                clock = max(clock, earliest)
            dur = duration_for(cat, int(c.get("avg_visit_duration") or 0))
            if clock + dur > end:           # would run past the user's window
                continue                    # skip; try to fit later/smaller stops
            mode = self._transport_leg(modes, prev, c)
            stops.append(POIStop(
                name=c["name"],
                place_id=c["place_id"],
                category_key=cat,
                lat=c["lat"],
                lng=c["lng"],
                arrival_time=f"{clock // 60:02d}:{clock % 60:02d}",
                duration_minutes=dur,
                description=c.get("description") or f"Visit {c['name']}.",
                rating=float(c.get("rating") or 0.0),
                travel_mode=mode,
                source="generated",
            ))
            clock += dur + 30               # visit + ~30 min travel buffer
            prev = c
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

    def _day_from_llm(self, day_no, plan: Dict, bucket: List[Dict], anchor, profile) -> DayPlan:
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
            stops=self._assign_schedule(chosen, anchor, profile),
        )

    def _day_fallback(self, day_no, ordered: List[Dict], anchor, profile) -> DayPlan:
        """Deterministic plan: time-of-day order + category durations."""
        return DayPlan(
            day_number=day_no,
            title=f"Day {day_no}",
            summary="Auto-generated day (no LLM; rules-based scheduling).",
            stops=self._assign_schedule(ordered, anchor, profile),
        )
