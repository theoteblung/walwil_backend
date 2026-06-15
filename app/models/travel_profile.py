"""
app/models/travel_profile.py
=============================
The Wala Wili category taxonomy.

Each of the 25 categories (originally Indonesian) is translated to English to
make Google searches and LLM prompts cleaner, and mapped to:
  * `places_types`   -> Google Places API (New) `includedType` values used to
                        search for matching POIs.
  * `search_terms`   -> plain-language query fragments used in Text Search and
                        in the LLM prompt.
  * `is_lodging`     -> True for accommodation categories (excluded from POI
                        day-planning; the hotel is handled separately).

A `TravelProfile` holds the user's slider value (0.0 - 1.0 confidence) per
category, plus the trip parameters (group size, transport, budget, days, hotel).
"""

from dataclasses import dataclass, field
from typing import Dict, List


@dataclass(frozen=True)
class Category:
    """One Wala Wili interest category."""
    key: str                 # stable machine key, e.g. "food_and_drink"
    label_id: str            # original Indonesian label (kept for the app/UI)
    label_en: str            # English label (used for search + prompts)
    places_types: List[str]  # Google Places (New) includedType values
    search_terms: List[str]  # query fragments for Text Search / LLM
    is_lodging: bool = False


# --- The full taxonomy. Order matches the list provided by the product team. ---
CATEGORIES: List[Category] = [
    Category("entertainment_and_games", "Hiburan & Permainan", "Entertainment & Games",
             ["amusement_center", "bowling_alley", "video_arcade"],
             ["arcade", "game center", "fun activities"]),
    Category("shopping", "Tempat Belanja", "Shopping",
             ["shopping_mall", "market", "store"],
             ["shopping mall", "market", "boutiques"]),
    Category("nightlife", "Hiburan malam", "Nightlife",
             ["night_club", "bar"],
             ["nightlife", "bars", "clubs"]),
    Category("spa_and_wellness", "Spa & Kebugaran", "Spa & Wellness",
             ["spa", "wellness_center", "gym"],
             ["spa", "wellness", "massage"]),
    Category("tours", "Tur", "Tours",
             ["tourist_attraction"],
             ["guided tours", "sightseeing tours"]),
    Category("outdoor_activities", "Aktivitas Luar Ruangan", "Outdoor Activities",
             ["hiking_area", "sports_complex", "adventure_sports_center"],
             ["outdoor activities", "hiking", "adventure"]),
    Category("sights_and_landmarks", "Pemandangan & Tengara", "Sights & Landmarks",
             ["tourist_attraction", "historical_landmark", "monument"],
             ["landmarks", "famous sights", "monuments"]),
    Category("concerts_and_shows", "Konser & Pertunjukan", "Concerts & Shows",
             ["concert_hall", "performing_arts_theater", "auditorium"],
             ["live shows", "concerts", "performances"]),
    Category("water_and_amusement_parks", "Taman Air & Taman Hiburan", "Water Parks & Amusement Parks",
             ["water_park", "amusement_park"],
             ["water park", "theme park", "amusement park"]),
    Category("nature_and_parks", "Wisata Alam & Taman", "Nature & Parks",
             ["park", "national_park", "botanical_garden", "garden"],
             ["nature", "parks", "scenic nature"]),
    Category("other", "Lainnya", "Other",
             ["point_of_interest"],
             ["points of interest"]),
    Category("transportation", "Transportasi", "Transportation",
             ["transit_station", "train_station", "bus_station"],
             ["transport hubs", "stations"]),
    Category("zoos_and_aquariums", "Kebun Binatang & Akuarium", "Zoos & Aquariums",
             ["zoo", "aquarium"],
             ["zoo", "aquarium", "wildlife"]),
    Category("entertainment", "Hiburan", "Entertainment",
             ["movie_theater", "cultural_center"],
             ["entertainment venues", "cinema"]),
    Category("food_and_drink", "Makanan & Minuman", "Food & Drink",
             ["restaurant", "meal_takeaway"],
             ["restaurants", "local food", "dining"]),
    Category("classes_and_workshops", "Kursus & Sanggar", "Classes & Workshops",
             ["point_of_interest"],
             ["workshops", "classes", "craft studios"]),
    Category("bed_and_breakfast", "B & B", "Bed & Breakfast",
             ["bed_and_breakfast"],
             ["bed and breakfast"], is_lodging=True),
    Category("sit_down_dining", "Duduk", "Sit-down Dining",
             ["restaurant"],
             ["sit-down restaurants", "dine-in"]),
    Category("hotel", "Hotel", "Hotel",
             ["hotel", "lodging"],
             ["hotels"], is_lodging=True),
    Category("specialty_lodging", "Penginapan Khusus", "Specialty Lodging",
             ["resort_hotel", "guest_house", "cottage"],
             ["unique stays", "resorts"], is_lodging=True),
    Category("fast_food", "Makanan cepat saji", "Fast Food",
             ["fast_food_restaurant", "meal_takeaway"],
             ["fast food"]),
    Category("cities", "Kota", "Cities",
             ["locality"],
             ["city highlights", "city center"]),
    Category("museums", "Museum", "Museums",
             ["museum", "art_gallery"],
             ["museums", "galleries"]),
    Category("cafes", "Kafé", "Cafés",
             ["cafe", "coffee_shop"],
             ["cafes", "coffee shops"]),
    Category("boat_tours_and_water_sports", "Tur dengan Perahu & Olahraga Air", "Boat Tours & Water Sports",
             ["marina"],
             ["boat tours", "water sports", "diving snorkeling"]),
]

# Quick lookups.
CATEGORY_BY_KEY: Dict[str, Category] = {c.key: c for c in CATEGORIES}
CATEGORY_BY_LABEL_ID: Dict[str, Category] = {c.label_id: c for c in CATEGORIES}


@dataclass
class TravelProfile:
    """A user's interest sliders + trip parameters."""
    # category key -> confidence 0.0 .. 1.0
    sliders: Dict[str, float] = field(default_factory=dict)
    party_size: int = 1
    transport: str = "driving"          # primary mode (kept for compatibility)
    transports: List[str] = field(default_factory=list)  # allowed modes (multi-select)
    budget: str = "medium"              # free text or low|medium|high
    days: int = 3
    start_hour: int = 9                 # day starts at this hour (24h)
    end_hour: int = 21                  # day ends by this hour (24h)
    destination: str = ""               # resolved city/place name
    destination_place_id: str = ""
    hotel_name: str = ""
    hotel_place_id: str = ""
    # --- Arrival / departure logistics ------------------------------------
    # How the user arrives at the destination (and departs). The pipeline
    # injects matching cards on day 1 (and the last day) so a Bali trip from
    # Surabaya by driving picks up a ferry leg, while one by flight starts at
    # the airport. Empty string = the user did not specify, so no arrival
    # cards are added.
    arrival_mode: str = ""              # "flight" | "driving" | "train" | "bus" | "ferry"
    arrival_from: str = ""              # free-text origin (city/place)
    arrival_from_place_id: str = ""
    return_mode: str = ""               # defaults to arrival_mode at request parsing
    return_to: str = ""                 # defaults to arrival_from at request parsing
    # Optional ad-hoc categories beyond the 22 predetermined ones, produced
    # by the LLM profile generator from the user's purpose + place choices.
    # Each item: {key, label_en, search_terms: [str], places_types: [str],
    # confidence: float}. Treated like a wanted category during discovery.
    custom_categories: List[Dict] = field(default_factory=list)

    def wanted_categories(self, threshold: float) -> List[Category]:
        """Non-lodging categories above the slider threshold, highest first."""
        scored = [
            (CATEGORY_BY_KEY[k], v)
            for k, v in self.sliders.items()
            if k in CATEGORY_BY_KEY and v >= threshold and not CATEGORY_BY_KEY[k].is_lodging
        ]
        scored.sort(key=lambda t: t[1], reverse=True)
        return [c for c, _ in scored]

    def slider_for(self, category_key: str) -> float:
        return float(self.sliders.get(category_key, 0.0))


# =====================================================================
#  SCHEDULING TABLES
#  Used by the itinerary service to decide HOW LONG a user stays at a
#  place and WHAT TIME OF DAY each category fits. Keyed by category key
#  so we don't have to bloat the Category dataclass.
# =====================================================================

# Typical visit duration per category, in minutes. Used when the POI has
# no curated avg_visit_duration of its own (the editorial DB field).
DEFAULT_DURATION_MIN: Dict[str, int] = {
    "museums": 120,
    "nature_and_parks": 120,
    "water_and_amusement_parks": 240,
    "zoos_and_aquariums": 150,
    "sights_and_landmarks": 60,
    "tours": 180,
    "boat_tours_and_water_sports": 180,
    "outdoor_activities": 150,
    "shopping": 90,
    "food_and_drink": 75,
    "sit_down_dining": 90,
    "fast_food": 30,
    "cafes": 45,
    "nightlife": 120,
    "concerts_and_shows": 150,
    "spa_and_wellness": 120,
    "entertainment": 120,
    "entertainment_and_games": 90,
    "classes_and_workshops": 120,
    "cities": 90,
    "transportation": 20,
    "other": 60,
}
DEFAULT_DURATION_FALLBACK = 90

# Preferred period of day per category (1=morning, 2=midday/meal,
# 3=afternoon, 4=evening/night). This is what stops a night club from
# being scheduled at 11:00 - evening categories sort to the end of the day
# and are anchored to an evening start time.
CATEGORY_PERIOD: Dict[str, int] = {
    "cafes": 1,
    "nature_and_parks": 1,
    "museums": 1,
    "sights_and_landmarks": 1,
    "tours": 1,
    "outdoor_activities": 1,
    "zoos_and_aquariums": 1,
    "boat_tours_and_water_sports": 1,
    "water_and_amusement_parks": 1,
    "food_and_drink": 2,
    "sit_down_dining": 2,
    "fast_food": 2,
    "shopping": 3,
    "cities": 3,
    "classes_and_workshops": 3,
    "spa_and_wellness": 3,
    "entertainment_and_games": 3,
    "transportation": 3,
    "other": 3,
    "entertainment": 4,
    "concerts_and_shows": 4,
    "nightlife": 4,
}
PERIOD_DEFAULT = 3

# Earliest clock hour a period is allowed to start. An evening (period 4)
# stop will never be scheduled before 19:00 even if the day has free time.
PERIOD_EARLIEST_HOUR: Dict[int, int] = {1: 9, 2: 11, 3: 13, 4: 19}


def duration_for(category_key: str, curated: int = 0) -> int:
    """Visit duration: curated value wins, else the category default."""
    if curated and curated > 0:
        return curated
    return DEFAULT_DURATION_MIN.get(category_key, DEFAULT_DURATION_FALLBACK)


def period_for(category_key: str) -> int:
    """Preferred period of day (1..4) for a category."""
    return CATEGORY_PERIOD.get(category_key, PERIOD_DEFAULT)
