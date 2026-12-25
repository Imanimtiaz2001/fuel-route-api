# Fuel Route API

Give it a start and a finish in the USA. It returns the driving route, the most cost-effective places to buy fuel on the way, the total spent on fuel, and a link to an interactive map.

Built with Django 6.1.4 and Django REST Framework. Routing comes from [OSRM](https://project-osrm.org) and map tiles from OpenStreetMap. Both are free and need no API key.

Author: Iman Imtiaz

## Run it

Needs Python 3.12 or newer.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py load_fuel_prices  # about a second, works offline
python manage.py runserver
```

Then open <http://127.0.0.1:8000/> for the map, or call the API:

```bash
curl "http://127.0.0.1:8000/api/route/?start=New%20York,%20NY&finish=Los%20Angeles,%20CA"
```

Other commands:

```bash
python manage.py test        # no network needed
python manage.py check_live  # plans a real trip against the live routing server and times it
```

The Postman collection is in `postman/`. Run the requests in order, and open the **Visualize** tab to see the map inside Postman.

## The API

`GET /api/route/` with query parameters, or `POST /api/route/` with the same fields as JSON or form data.

| Field | Required | Meaning |
|---|---|---|
| `start`, `finish` | yes | `City, ST`, a ZIP code, `lat,lng`, a street address or a landmark with its city and state |
| `start_fuel_gallons` | no | Fuel already in the tank and paid for, 0 to 50. Default 0 |
| `stop_penalty` | no | Dollars a stop must save to be worth making. Default 2. Use 0 for the lowest possible cost |

Successful responses include the resolved places, the route as a GeoJSON LineString, the interactive map URL, and a list of fuel stops with per-stop cost, fuel on arrival, and estimated round-trip detour. The summary distinguishes the route miles from the estimated driving miles, and shows gallons purchased and the fuel bill in USD.

API errors use `{"error": {"code": "...", "message": "...", "fields": {...}}}`:

| Status | When |
|---|---|
| 400 | Missing or invalid input, unknown place, place outside the USA |
| 422 | No road between the places, or a gap between stations longer than one tank |
| 404, 405, 415 | Missing path, unsupported method or unsupported media type. Django displays its own 404 page in debug mode. |
| 502 | The free routing or geocoding service is down |
| 503 | `load_fuel_prices` has not been run |

## How it works

1. **Find the two places.** City names, ZIP codes and coordinates are looked up in bundled data, with no network call.
2. **Get the route.** One call to OSRM. The result is cached for 24 hours.
3. **Find stations near the route.** Stations within 10 miles are kept. The search widens to 25 and then 50 miles only if there would otherwise be a gap longer than one tank. Fuel required for each selected station's estimated round trip is included in range and cost.
4. **Choose the stops.** An exact dynamic programme (`fuelroute/services/optimizer.py`) picks where to stop and how much to buy.

### External calls

| Request | Calls |
|---|---|
| City, ZIP or coordinates | 1 (routing) |
| Same trip again | 0 |
| Two street addresses | 3 (US Census geocoder twice, routing once) |

The routing service tries a backup OSRM server on timeout or an invalid reply. Address lookup can fall back from Census to Nominatim. If both street addresses require fallback, the total can exceed three calls. `external_calls` reports the upstream calls for successful requests. Concurrent requests for the same route share the successful lookup in a single server process.

### Speed

The first request loads the place and station indexes and waits for public routing. Repeated requests reuse the route geometry and run the local fuel optimizer. The API response includes a `Server-Timing` header for measuring the whole request.

### Choosing the stops

The default objective is fuel cost plus $2 per stop. The reported bill includes purchased fuel only. Set `stop_penalty=0` to minimize estimated fuel cost among the stations in the selected corridor. The response gives the corresponding cost in `lowest_cost_ignoring_number_of_stops`.

## Assumptions

- **Departure.** With zero initial fuel, the vehicle is assumed to start at the first listed station shown within 15 miles of the requested origin. Get to that station before starting the planned trip. If none is listed nearby, provide fuel already in the tank or choose a start at a listed station. The bill excludes travel to that departure station.
- **Detours.** The price file gives towns and highway exits without station coordinates. Town centers approximate pump positions. For selected stops after departure, the optimizer uses a straight-line approach and return. `distance_miles` is the OSRM route length and `estimated_driving_miles` adds these detours. Use verified station access and leave a fuel reserve for actual driving.
- **Prices.** The loader keeps the lowest listed price per US station ID. It imports 6,626 US stations from 8,151 input rows and skips 620 Canadian rows.
- **Landmarks.** Include city and state, for example `Navy Pier, Chicago, IL`. The geocoder rejects a landmark match outside the specified locality. The response shows the resolved origin and destination.

## Configuration

Everything has a default that works locally. Optional environment variables: `VEHICLE_RANGE_MILES`, `VEHICLE_MPG`, `STOP_PENALTY_USD`, `OSRM_URLS`, `HTTP_USER_AGENT`, `DJANGO_DEBUG`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`.

The public OSRM servers are for light use. For production, point `OSRM_URLS` at your own server and use a shared cache such as Redis.

## Data sources

Town locations: [GeoNames](https://www.geonames.org) (CC BY 4.0). ZIP codes: the `zipcodes` package (MIT). US outline: `us-atlas`, from US Census Bureau data (ISC). `scripts/build_gazetteer.py` rebuilds these files.
