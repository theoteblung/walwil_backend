# Wala Wili — Itinerary Backend (MVP)

Python/Flask REST backend that turns a destination + interest sliders into a
day-by-day, **geographically logical** itinerary, displayed in editable cards.
LLM-assisted (Gemini cheapest by default, Claude optional) with a deterministic
fallback so it always produces something.

## Quick start (local)

```bash
# 1. install
pip install -r requirements.txt

# 2. configure
cp config.ini.example config.ini
#   edit config.ini -> add your Google Maps key + Gemini key

# 3. run
python run.py
#   open http://localhost:8000
```

## Run in Docker

```bash
# uses config.ini mounted read-only (see docker-compose.yml)
docker compose up --build
# open http://localhost:8000
```

## Required API keys
- **Google Maps Platform** key with **Geocoding API**, **Places API (New)**, and
  **Routes API** enabled.
- **Gemini** key (Google AI Studio) — cheapest for testing. Or a **Claude** key
  and set `[llm] provider = claude`.

## Endpoints
| Method | Path | Purpose |
|---|---|---|
| GET | `/health` | health check |
| GET | `/api/categories` | the 25 categories for slider UI |
| POST | `/api/itinerary/generate` | generate an itinerary |
| GET | `/api/places/autocomplete?q=` | location search box |
| GET | `/api/places/geocode?q=` | name → coordinates |
| GET | `/api/places/search?q=&near=` | find places to add to a day |

See **DOCUMENTATION.md** for the full contract and per-function docs.

## Test the logic without any keys
```bash
python - <<'PY'
from app.services.itinerary_service import ItineraryService
from app.services.google_maps_service import GoogleMapsService
from app.services.llm_service import LLMService
from app.models.schemas import GenerateItineraryRequest

class FakeMaps(GoogleMapsService):
    def __init__(self): self.api_key='fake'
    def geocode(self,q): return {'name':'TestCity','place_id':'p','lat':0.0,'lng':100.4,
        'viewport':{'northeast':{'lat':.1,'lng':100.6},'southwest':{'lat':-.1,'lng':100.2}}}
    def text_search(self,*a,**k):
        return ([{'place_id':f'w{i}','name':f'West-{i}','lat':.01*i,'lng':100.30,'rating':4.5,'user_ratings':1200} for i in range(4)]
              + [{'place_id':f'e{i}','name':f'East-{i}','lat':.01*i,'lng':100.55,'rating':4.2,'user_ratings':800} for i in range(4)])

svc=ItineraryService(maps=FakeMaps(),llm=LLMService())
req=GenerateItineraryRequest.from_json({'destination':{'name':'TestCity'},
    'sliders':{'food_and_drink':.9},'days':2})
for d in svc.generate(req).to_dict()['days']:
    print('Day',d['day_number'],[s['name'] for s in d['stops']])
PY
```

## Things you may want to add next (not in this MVP)
- **Persistence**: a Postgres table of `{place_id + your editorial fields}`
  (ticket price, avg visit duration, editorial boost). `place_id` is the only
  Google field you may store indefinitely.
- **Auth**: API key / JWT on the REST endpoints before mobile ships.
- **Rate limiting** (e.g. Flask-Limiter) to protect your Maps/LLM spend.
- **Caching**: cache `{place_id}` per city to skip re-discovery (ToS-compliant).
- **Routes API on confirm**: call `optimize_order()` for the final route +
  polyline + ETAs once the user accepts a day (kept out of the hot path to save
  cost; nearest-neighbour powers the instant preview).
- **Tests**: pytest around `clustering.py`, `schemas.py`, and a mocked service.
- **Group profiles**: merge multiple sliders (avg soft scores, union hard
  constraints) for multi-traveller trips.
