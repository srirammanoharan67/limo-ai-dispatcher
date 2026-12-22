"""Loads one region's business data (rates, fleet, bookings, customers, peak dates)."""
import csv
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache

from .regions import DATA, DEFAULT_REGION, load_region  # DATA re-exported for app.main


def _rows(folder, name):
    with open(folder / name, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def norm_phone(p):
    d = "".join(c for c in (p or "") if c.isdigit())
    return d[-10:] if len(d) >= 10 else ""


@dataclass
class Store:
    cfg: dict = field(default_factory=dict)
    rates: dict = field(default_factory=dict)       # class -> dict of numbers
    vehicles: list = field(default_factory=list)
    busy: dict = field(default_factory=dict)        # vehicle_id -> [(start, end)]
    by_email: dict = field(default_factory=dict)
    by_phone: dict = field(default_factory=dict)
    peak: dict = field(default_factory=dict)        # date -> (name, type)


@lru_cache(maxsize=None)
def load_store(region: str = DEFAULT_REGION) -> Store:
    cfg = load_region(region)
    d = cfg["_dir"]
    s = Store(cfg=cfg)
    for r in _rows(d, "rate_card.csv"):
        s.rates[r["vehicle_class"]] = {
            "seats": int(r["seats"]),
            "hourly": float(r["hourly_rate"]),
            "min_weekday": int(r["min_hours_weekday"]),
            "min_weekend": int(r["min_hours_weekend"]),
            "min_peak": int(r["min_hours_peak"]),
            "airport": float(r["airport_flat_rate"]) if r["airport_flat_rate"] else None,
            "ac": (r.get("ac") or "").strip().lower() or None,   # "yes" / "no" / None (not specified)
        }
    s.vehicles = _rows(d, "vehicles.csv")
    for b in _rows(d, "bookings.csv"):
        if b["status"] in ("confirmed", "completed", "no_show"):
            s.busy.setdefault(b["vehicle_id"], []).append(
                (datetime.fromisoformat(b["start"]), datetime.fromisoformat(b["end"])))
    for c in _rows(d, "customers.csv"):
        if c["email"]:
            s.by_email[c["email"].strip().lower()] = c
        p = norm_phone(c["phone"])
        if p:
            s.by_phone[p] = c
    for r in _rows(d, "peak_dates.csv"):
        s.peak[date.fromisoformat(r["date"])] = (r["name"], r["type"])
    return s
