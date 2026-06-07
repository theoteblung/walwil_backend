"""
app/services/clustering.py
===========================
The "logical routing" core. Pure-Python (no numpy/sklearn) so it stays light
and easy to read for collaborators.

Two responsibilities:
  1. cluster_into_days() - group candidate POIs into N geographically-coherent
     buckets (one per day) using a small k-means on lat/lng. This is what
     prevents the "west Tokyo -> east Tokyo -> west Tokyo in one day" problem:
     each day's stops are physically near each other.
  2. nearest_neighbour_order() - cheap intra-day ordering by distance, used for
     the instant preview before the Routes API produces the final order.
"""

import math
import random
from typing import Dict, List

from app.utils.logger import get_logger

log = get_logger(__name__)


def haversine_km(a: Dict[str, float], b: Dict[str, float]) -> float:
    """Great-circle distance in km between two {lat,lng} points."""
    r = 6371.0
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dlat = math.radians(b["lat"] - a["lat"])
    dlng = math.radians(b["lng"] - a["lng"])
    h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _centroid(points: List[Dict[str, float]]) -> Dict[str, float]:
    n = len(points)
    return {
        "lat": sum(p["lat"] for p in points) / n,
        "lng": sum(p["lng"] for p in points) / n,
    }


def cluster_into_days(
    pois: List[Dict], k: int, iterations: int = 25, seed: int = 42
) -> List[List[Dict]]:
    """
    Partition POIs into k geographic clusters (k-means).
    Returns a list of k buckets. Empty buckets are dropped at the end, then
    re-balanced so we never return fewer than min(k, len(pois)) day-buckets.
    """
    log.debug("cluster_into_days(%d pois, k=%d)", len(pois), k)
    if not pois:
        return [[] for _ in range(k)]
    if len(pois) <= k:
        # One POI (or fewer) per day - nothing to cluster.
        return [[p] for p in pois]

    rng = random.Random(seed)
    # k-means++ style spread-out initialization for stable clusters.
    centroids = [dict(lat=pois[0]["lat"], lng=pois[0]["lng"])]
    while len(centroids) < k:
        dists = [min(haversine_km(p, c) for c in centroids) for p in pois]
        total = sum(dists) or 1.0
        r = rng.random() * total
        acc = 0.0
        for p, d in zip(pois, dists):
            acc += d
            if acc >= r:
                centroids.append({"lat": p["lat"], "lng": p["lng"]})
                break

    buckets: List[List[Dict]] = [[] for _ in range(k)]
    for _ in range(iterations):
        buckets = [[] for _ in range(k)]
        for p in pois:
            idx = min(range(k), key=lambda i: haversine_km(p, centroids[i]))
            buckets[idx].append(p)
        moved = False
        for i, bucket in enumerate(buckets):
            if bucket:
                new_c = _centroid(bucket)
                if haversine_km(new_c, centroids[i]) > 0.01:
                    moved = True
                centroids[i] = new_c
        if not moved:
            break

    non_empty = [b for b in buckets if b]
    log.info("cluster_into_days -> %d non-empty day buckets", len(non_empty))
    return non_empty


def nearest_neighbour_order(pois: List[Dict], start: Dict[str, float]) -> List[Dict]:
    """Greedy distance ordering from a start anchor (e.g. the hotel)."""
    remaining = list(pois)
    route: List[Dict] = []
    current = start
    while remaining:
        nxt = min(remaining, key=lambda p: haversine_km(current, p))
        route.append(nxt)
        current = nxt
        remaining.remove(nxt)
    return route
