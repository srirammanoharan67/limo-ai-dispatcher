"""Service regions (Austin brief, Chennai...). Each region = a JSON config + its own CSV folder.
Add a new city/country by copying data/regions/in_chennai.json and data/in_chennai/ and editing them."""
import os
import json
import math
from functools import lru_cache
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv("DATA_DIR") or BASE / "data")
DEFAULT_REGION = "in_chennai"

@lru_cache(maxsize=None)
def load_region(key: str) -> dict:
    path = DATA / "regions" / f"{key}.json"
    if not path.exists():
        raise KeyError(key)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    cfg["_dir"] = DATA / cfg["data_dir"] if cfg.get("data_dir") else DATA
    cfg["_cities"] = city_names(cfg)
    return cfg


def region_keys(include_hidden: bool = False):
    keys = sorted(p.stem for p in (DATA / "regions").glob("*.json"))
    return keys if include_hidden else [k for k in keys if not load_region(k).get("hidden")]


def city_names(cfg) -> set:
    out = set()
    for a in cfg["areas"]:
        out.add(a["name"].lower())
        out.update(x.lower() for x in a.get("aliases", []))
    return out


def display_cities(cfg) -> list:
    names = [a["name"] for a in cfg["areas"]]
    for a in cfg["areas"]:
        names += a.get("aliases", [])
    return names


def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def locate(lat: float, lon: float) -> dict:
    """Which service area (if any) contains this GPS point? Pure maths, no internet needed."""
    best_in, nearest = None, None
    for key in region_keys():
        cfg = load_region(key)
        for a in cfg["areas"]:
            km = haversine_km(lat, lon, a["lat"], a["lon"])
            if nearest is None or km < nearest["km"]:
                nearest = {"region": key, "city": a["name"], "km": round(km, 1)}
            if km <= a["radius_km"] and (best_in is None or km < best_in["km"]):
                best_in = {"region": key, "city": a["name"], "km": round(km, 1)}
    if best_in:
        return {"in_service_area": True, **best_in}
    return {"in_service_area": False, "region": None, "city": None, "nearest": nearest}
