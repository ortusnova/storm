"""Geocoding (Nominatim + SQLite GeoCache), Haversine distance, and US regional fan-out."""

import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import requests
from sqlalchemy import select

from ..store.db import Database
from ..store.models import GeoCache

log = logging.getLogger("storm.product_hunt.geo")

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "STORM-ProductHunt/1.0 (local research tool)"
_RATE_LOCK = threading.Lock()
_LAST_CALL = 0.0

# Approximate geographic centroids for US states + DC (used for instant state lookup & radius fan-out).
US_STATES: Dict[str, Tuple[str, float, float]] = {
    "AL": ("Alabama", 32.806671, -86.791130),
    "AK": ("Alaska", 61.370716, -152.404419),
    "AZ": ("Arizona", 33.729759, -111.431221),
    "AR": ("Arkansas", 34.969704, -92.373123),
    "CA": ("California", 36.116203, -119.681564),
    "CO": ("Colorado", 39.059811, -105.311104),
    "CT": ("Connecticut", 41.597782, -72.755371),
    "DE": ("Delaware", 39.318523, -75.507141),
    "DC": ("District of Columbia", 38.897438, -77.026817),
    "FL": ("Florida", 27.766279, -81.686783),
    "GA": ("Georgia", 33.040619, -83.643074),
    "HI": ("Hawaii", 21.094318, -157.498337),
    "ID": ("Idaho", 44.240459, -114.478828),
    "IL": ("Illinois", 40.349457, -88.986137),
    "IN": ("Indiana", 39.849426, -86.258278),
    "IA": ("Iowa", 42.011539, -93.210526),
    "KS": ("Kansas", 38.526600, -96.726486),
    "KY": ("Kentucky", 37.668140, -84.670067),
    "LA": ("Louisiana", 31.169546, -91.867805),
    "ME": ("Maine", 44.693947, -69.381927),
    "MD": ("Maryland", 39.063946, -76.802101),
    "MA": ("Massachusetts", 42.230171, -71.530106),
    "MI": ("Michigan", 43.326618, -84.536095),
    "MN": ("Minnesota", 45.694454, -93.900192),
    "MS": ("Mississippi", 32.741646, -89.678696),
    "MO": ("Missouri", 38.456085, -92.288368),
    "MT": ("Montana", 46.921925, -110.454353),
    "NE": ("Nebraska", 41.125370, -98.268082),
    "NV": ("Nevada", 38.313515, -117.055374),
    "NH": ("New Hampshire", 43.452492, -71.563896),
    "NJ": ("New Jersey", 40.298904, -74.521011),
    "NM": ("New Mexico", 34.840515, -106.248482),
    "NY": ("New York", 42.165726, -74.948051),
    "NC": ("North Carolina", 35.630066, -79.806419),
    "ND": ("North Dakota", 47.528912, -99.784012),
    "OH": ("Ohio", 40.388783, -82.764915),
    "OK": ("Oklahoma", 35.565342, -96.928917),
    "OR": ("Oregon", 44.572021, -122.070938),
    "PA": ("Pennsylvania", 40.590752, -77.209755),
    "RI": ("Rhode Island", 41.680893, -71.511780),
    "SC": ("South Carolina", 33.856892, -80.945007),
    "SD": ("South Dakota", 44.299782, -99.438828),
    "TN": ("Tennessee", 35.747845, -86.692345),
    "TX": ("Texas", 31.054487, -97.563461),
    "UT": ("Utah", 40.150032, -111.862434),
    "VT": ("Vermont", 44.045876, -72.710686),
    "VA": ("Virginia", 37.769337, -78.169968),
    "WA": ("Washington", 47.400902, -121.490494),
    "WV": ("West Virginia", 38.491226, -80.954456),
    "WI": ("Wisconsin", 44.268543, -89.616508),
    "WY": ("Wyoming", 42.755966, -107.302490),
}

_STATE_BY_NAME = {name.lower(): code for code, (name, _, _) in US_STATES.items()}


@dataclass
class GeoPoint:
    lat: float
    lng: float
    formatted_address: str = ""
    state_code: Optional[str] = None
    country_code: Optional[str] = None


def haversine_miles(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 3958.7613
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def expand_states_within_radius(lat: float, lng: float, radius_miles: float, pad_miles: float = 160.0) -> List[str]:
    """US state names whose territory can overlap `radius_miles` from (lat, lng), closest first."""
    cutoff = radius_miles + pad_miles
    found = []
    for code, (name, slat, slng) in US_STATES.items():
        d = haversine_miles(lat, lng, slat, slng)
        if d <= cutoff:
            found.append((d, name, code))
    found.sort(key=lambda item: item[0])
    return [name for _, name, _ in found]


def _builtin_lookup(query: str) -> Optional[GeoPoint]:
    q = " ".join(query.strip().split())
    up = q.upper()
    if up in US_STATES:
        name, lat, lng = US_STATES[up]
        return GeoPoint(lat=lat, lng=lng, formatted_address=f"{name}, USA", state_code=up, country_code="US")
    low = q.lower()
    if low in _STATE_BY_NAME:
        code = _STATE_BY_NAME[low]
        name, lat, lng = US_STATES[code]
        return GeoPoint(lat=lat, lng=lng, formatted_address=f"{name}, USA", state_code=code, country_code="US")
    # Handle "City, ST" fallback to state centroid if Nominatim fails later; don't short-circuit here.
    return None


def _state_fallback(query: str) -> Optional[GeoPoint]:
    """If Nominatim is unreachable, fall back to a mentioned US state centroid so local filtering degrades gracefully."""
    parts = [p.strip() for p in query.replace(",", " ").split() if p.strip()]
    for token in reversed(parts):
        up = token.upper()
        if up in US_STATES:
            name, lat, lng = US_STATES[up]
            return GeoPoint(lat=lat, lng=lng, formatted_address=query, state_code=up, country_code="US")
    low = query.lower()
    for name, code in _STATE_BY_NAME.items():
        if name in low:
            full, lat, lng = US_STATES[code]
            return GeoPoint(lat=lat, lng=lng, formatted_address=f"{full}, USA", state_code=code, country_code="US")
    return None


def _nominatim_lookup(query: str) -> Optional[GeoPoint]:
    global _LAST_CALL
    with _RATE_LOCK:
        wait = 1.05 - (time.monotonic() - _LAST_CALL)
        if wait > 0:
            time.sleep(wait)
        _LAST_CALL = time.monotonic()
    try:
        r = requests.get(
            NOMINATIM_URL,
            params={"q": query, "format": "json", "addressdetails": 1, "limit": 1},
            headers={"User-Agent": USER_AGENT},
            timeout=(5, 10),
        )
        r.raise_for_status()
        rows = r.json()
    except Exception as e:  # noqa: BLE001
        log.debug("Nominatim lookup failed for %r: %s", query, e)
        return None
    if not rows:
        return None
    hit = rows[0]
    addr = hit.get("address") or {}
    iso_state = str(addr.get("ISO3166-2-lvl4") or "")
    state_code = iso_state.split("-")[-1].upper() if "-" in iso_state else None
    country_code = str(addr.get("country_code") or "").upper() or None
    return GeoPoint(
        lat=float(hit["lat"]),
        lng=float(hit["lon"]),
        formatted_address=str(hit.get("display_name") or query),
        state_code=state_code,
        country_code=country_code,
    )


def geocode(database: Optional[Database], query: str, allow_network: bool = True) -> Optional[GeoPoint]:
    """Resolve a place name or address to (lat, lng), caching permanently in `geo_cache`."""
    key = " ".join((query or "").strip().lower().split())
    if not key:
        return None

    if database is not None:
        with database.read() as db:
            cached = db.scalar(select(GeoCache).where(GeoCache.query_key == key))
            if cached is not None:
                return GeoPoint(
                    lat=cached.lat,
                    lng=cached.lng,
                    formatted_address=cached.formatted_address or query,
                    state_code=cached.state_code,
                    country_code=cached.country_code,
                )

    point = _builtin_lookup(query)
    if point is None and allow_network:
        point = _nominatim_lookup(query)
    if point is None:
        point = _state_fallback(query)

    if point is not None and database is not None:
        with database.write() as db:
            exists = db.scalar(select(GeoCache.id).where(GeoCache.query_key == key))
            if exists is None:
                db.add(
                    GeoCache(
                        query_key=key,
                        lat=point.lat,
                        lng=point.lng,
                        formatted_address=point.formatted_address,
                        state_code=point.state_code,
                        country_code=point.country_code,
                    )
                )
    return point
