"""Approximate nearest populated place using bundled offline GeoNames data."""

import math
import threading
from functools import lru_cache

_cells = None
_lock = threading.Lock()


def _dataset():
    global _cells
    if _cells is None:
        with _lock:
            if _cells is None:
                import geonamescache

                geo = geonamescache.GeonamesCache(min_city_population=1000)
                countries = geo.get_countries()
                cells = {}
                for city in geo.get_cities().values():
                    lat, lon = float(city["latitude"]), float(city["longitude"])
                    country = countries.get(city["countrycode"], {}).get(
                        "name", city["countrycode"]
                    )
                    key = (math.floor(lat), (math.floor(lon) + 180) % 360 - 180)
                    cells.setdefault(key, []).append((lat, lon, city["name"], country))
                _cells = cells
    return _cells


@lru_cache(maxsize=20000)
def nearest_place(latitude, longitude):
    """Return a nearby place label, or None when no listed place is within 40 km."""
    latitude, longitude = round(latitude, 3), round(longitude, 3)
    cells = _dataset()
    lat_bucket, lon_bucket = math.floor(latitude), math.floor(longitude)
    # A 40 km radius spans less than one degree of latitude. Account for
    # expanding longitude distances near the poles and wrap at the dateline.
    cos_lat = math.cos(math.radians(min(89.9999, abs(latitude) + 0.36)))
    lon_range = min(180, math.ceil(40 / (111 * max(cos_lat, 0.000001))) + 1)
    lat_rad = math.radians(latitude)
    nearest, best = None, 40.0
    for lat_cell in range(max(-90, lat_bucket - 1), min(89, lat_bucket + 1) + 1):
        for offset in range(-lon_range, lon_range + 1):
            lon_cell = (lon_bucket + offset + 180) % 360 - 180
            for lat, lon, name, country in cells.get((lat_cell, lon_cell), ()):
                dlat = math.radians(lat - latitude)
                dlon = math.radians(lon - longitude)
                haversine = (
                    math.sin(dlat / 2) ** 2
                    + math.cos(lat_rad)
                    * math.cos(math.radians(lat))
                    * math.sin(dlon / 2) ** 2
                )
                distance = 12742 * math.asin(min(1, math.sqrt(max(0, haversine))))
                if distance < best:
                    nearest, best = f"{name}, {country}", distance
    return nearest
