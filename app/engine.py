"""Deterministic decision engine: policy rules, availability, and pricing.
Money and availability are NEVER left to an LLM; they are computed here from the region's CSVs and settings."""
from datetime import date, datetime, timedelta

from . import bookings, extract as ex
from .data import Store, load_store, norm_phone
from .regions import DEFAULT_REGION
from .replies import build_reply, money

BUFFER = timedelta(minutes=30)
AIRPORT_WINDOW = timedelta(minutes=90)


# ------------------------------------------------------------------ pricing helpers
def is_peak(d: date, store: Store) -> bool:
    return d in store.peak or (d.weekday() == 5 and d.month in store.cfg["peak_saturday_months"])


def day_type(d: date, store: Store) -> str:
    if is_peak(d, store):
        return "peak"
    return "weekend" if d.weekday() in (4, 5) else "weekday"


def is_half_deposit(d: date, service: str, store: Store) -> bool:
    dep = store.cfg["deposit"]
    return service in dep["half_services"] or (dep["half_on_peak"] and is_peak(d, store))


def deposit_for(d: date, service: str, total: float, store: Store) -> float:
    if is_half_deposit(d, service, store):
        return round(total * 0.5, 2)
    return float(store.cfg["deposit"]["standard"])


def balance_due(d: date, half: bool, store: Store):
    bal = store.cfg["balance"]
    if bal["mode"] != "days_before":
        return d
    if not half:
        days = bal["standard"]
    else:
        days = bal["race"] if store.peak.get(d, ("", ""))[1] == "race" else bal["half"]
    return d - timedelta(days=days)


def ac_ok(rate: dict, pref) -> bool:
    """pref is "ac", "nonac" or None. Classes that don't say AC / Non-AC (the Austin data) always match."""
    return not pref or rate["ac"] is None or (rate["ac"] == "yes") == (pref == "ac")


def free_vehicles(store: Store, vclass: str, start, end, airport: bool, live=None):
    live = live or {}
    out = []
    for v in store.vehicles:
        if v["vehicle_class"] != vclass or (airport and v["airport_ok"] != "yes"):
            continue
        if not any(start < e + BUFFER and end > s - BUFFER for s, e in store.busy.get(v["vehicle_id"], []) + live.get(v["vehicle_id"], [])):
            out.append(v["vehicle_id"])
    return out


def build_options(store: Store, d: date, hhmm: str, pax: int, hours, service: str, is_airport: bool,
                  check_availability: bool = True, live=None, ac=None):
    start = datetime.combine(d, datetime.strptime(hhmm, "%H:%M").time())
    dt = day_type(d, store)
    pct = store.cfg["surcharge"]["pct"]
    opts = []
    for cls, r in store.rates.items():
        if r["seats"] < pax or not ac_ok(r, ac):
            continue
        if is_airport:
            if r["airport"] is None:
                continue
            billed, charge, end = 0, r["airport"], start + AIRPORT_WINDOW
        else:
            billed = max(hours, r[f"min_{dt}"])
            charge, end = billed * r["hourly"], start + timedelta(hours=billed)
        vehicles = free_vehicles(store, cls, start, end, is_airport, live) if check_availability else ["-"]
        if not vehicles:
            continue
        charge = round(charge, 2)
        grat = round(charge * pct / 100, 2)
        total = round(charge + grat, 2)
        opts.append({
            "vehicle_class": cls, "vehicle_id": vehicles[0], "seats": r["seats"],
            "billed_hours": billed, "hourly_rate": r["hourly"] if not is_airport else None,
            "vehicle_charge": charge, "gratuity": grat, "total": total,
            "deposit": deposit_for(d, service, total, store),
            "start": start.isoformat(timespec="minutes"), "end": end.isoformat(timespec="minutes"),
        })
    opts.sort(key=lambda o: (o["seats"], o["total"]))
    return opts, dt


# ------------------------------------------------------------------ customer lookup
def find_customer(req, store: Store):
    form = req.get("form") or {}
    for email in (req.get("from_email"), form.get("email")):
        if email and email.strip().lower() in store.by_email:
            return store.by_email[email.strip().lower()]
    for ph in (req.get("from_phone"), form.get("phone")):
        p = norm_phone(ph)
        if p and p in store.by_phone:
            return store.by_phone[p]
    return None


# ------------------------------------------------------------------ main decision
def decide(
    req: dict,
    store: Store = None,
    llm=None,
    use_live: bool = False,
    allow_short_notice: bool = False,
) -> dict:
    store = store or load_store(req.get("region") or DEFAULT_REGION)
    cfg = store.cfg
    lim = cfg["limits"]
    received = datetime.fromisoformat(req["received_at"])
    today = received.date()
    info = ex.extract(req, today)
    if llm:  # optional: let a free LLM fill gaps the rules couldn't read (never prices/availability)
        info = llm.fill_gaps(req, info, today)

    first = (req.get("from_name") or "there").split()[0]
    dec = {"request_id": req["request_id"], "region": cfg["key"], "currency": cfg["currency"], "action": None, "reason": None,
           "service_type": info["service_type"],
           "date": info["date"].isoformat() if info["date"] else None,
           "pickup_time": info["time"], "passengers": info["passengers"], "hours": info["hours"],
           "pickup": info["pickup"], "drop": info.get("drop"), "ac": info.get("ac"), "under21": info["under21"], "missing": [],
           "customer_flags": None, "internal_note": ""}

    def finish(action, reason, **kw):
        dec.update(action=action, reason=reason, **kw)
        dec["draft_reply"] = build_reply(dec, first, info, cfg)
        if llm and dec["action"] in ("quote", "ask_customer", "decline"):
            dec["draft_reply"] = llm.polish(dec["draft_reply"], cfg["business"]["name"])
        return dec

    # 1. not a booking request at all
    if info["intent"] == "spam":
        return finish("ignore", "spam_or_irrelevant")
    if info["intent"] in ("change", "complaint"):
        return finish("escalate", "booking_change" if info["intent"] == "change" else "complaint_or_billing")

    # 2. customer flags (blocked customers are never quoted, they go to the owner/dispatcher)
    cust = find_customer(req, store)
    if cust and cust["flags"]:
        dec["customer_flags"] = cust["flags"]
        if cust["flags"] == "blocked":
            return finish("escalate", "blocked_customer",
                          internal_note=f"Blocked customer {cust['customer_id']} ({cust['notes']}). Do not quote; hand to the owner.")
        if cust["flags"] == "no_show_history":
            dec["internal_note"] = "Customer has a no-show history; consider asking for the deposit up front."
        if cust["flags"] == "vip":
            dec["internal_note"] = "VIP / corporate account."

    # 3. outside our service area
    if ex.out_of_area(info["pickup"], cfg) or ex.city_outside(info.get("city"), cfg):
        return finish("decline", "out_of_area")

    # 3b. outstation trips (pickup inside, destination in another city) are priced by distance by a person
    if cfg.get("outstation") == "escalate" and (ex.city_outside(info.get("dest_city"), cfg) or ex.out_of_area(info.get("drop"), cfg)):
        return finish("escalate", "outstation_trip",
                      internal_note=f"Drop {info.get('drop') or ''} {info.get('dest_city') or ''} is outside the local area; quote by distance.")

    # 4. too big for the quoting system
    pax = info["passengers"]
    if pax and pax > lim["max_passengers"]:
        return finish("escalate", "big_job_passengers")
    if pax and info["is_airport"] and pax > lim["airport_max_passengers"]:
        return finish("escalate", "big_job_airport_group")

    # 5. missing details -> ask the customer
    missing = []
    if not info["date"] or info["date_past"]:
        missing.append("date")
    if not info["time"]:
        missing.append("time")
    if not pax:
        missing.append("passengers")
    if not info["pickup"]:
        missing.append("pickup")
    if not info["is_airport"] and not info["hours"]:
        missing.append("hours")
    for field in info.get("ambiguities", []):
        if field not in missing:
            missing.append(field)
    if missing:
        note = "The date given looks like it has already passed." if info["date_past"] else ""
        return finish("ask_customer", "missing_" + "_".join(missing), missing=missing, internal_note=note)

    # 6. short notice (a dispatcher must confirm a driver is free)
    start = datetime.combine(info["date"], datetime.strptime(info["time"], "%H:%M").time())
    if not allow_short_notice and start - received < timedelta(hours=24):
        return finish("escalate", "short_notice")

    # 7. price first (a very big job goes to a person whether or not a vehicle is free), then availability
    big = lim["big_total"]
    ac = info.get("ac")
    if ac and not any(r["seats"] >= pax and ac_ok(r, ac) and (not info["is_airport"] or r["airport"] is not None)
                      for r in store.rates.values()):
        return finish("decline", "no_matching_vehicle_type",
                      internal_note=f"No {'AC' if ac == 'ac' else 'Non-AC'} vehicle seats {pax} passengers" + (" for airport trips." if info["is_airport"] else "."))
    sized, _ = build_options(store, info["date"], info["time"], pax, info["hours"], info["service_type"],
                             info["is_airport"], check_availability=False, ac=ac)
    if sized and sized[0]["total"] > big:
        return finish("escalate", "big_job_over_limit", internal_note=f"Quote would be {money(sized[0]['total'], cfg)}.")
    live = bookings.live_busy(cfg["key"], bookings.hold_hours(lim.get("hold_hours", 24))) if use_live else {}
    opts, dt = build_options(store, info["date"], info["time"], pax, info["hours"], info["service_type"], info["is_airport"], live=live, ac=ac)
    if not opts:
        return finish("decline", "fully_booked",
                      internal_note="Every vehicle big enough is already booked at that time (30-minute buffer applied).")
    best = opts[0]
    if best["total"] > big:
        return finish("escalate", "big_job_over_limit", internal_note=f"Quote would be {money(best['total'], cfg)}.")

    half = is_half_deposit(info["date"], info["service_type"], store)
    due = balance_due(info["date"], half, store)
    s = cfg["surcharge"]
    dec.update(
        vehicle_id=best["vehicle_id"], vehicle_class=best["vehicle_class"], vehicle_label=cfg["labels"].get(best["vehicle_class"], best["vehicle_class"]),
        billed_hours=best["billed_hours"],
        vehicle_charge=best["vehicle_charge"], gratuity=best["gratuity"], total=best["total"],
        deposit=best["deposit"], day_type=dt, window_start=best["start"], window_end=best["end"],
        balance_due_date=due.isoformat(), pay_in_full_now=cfg["balance"]["mode"] == "days_before" and due <= today,
        breakdown=[{"label": "Vehicle charge", "display": money(best["vehicle_charge"], cfg)},
                   {"label": f"{s['label']} ({s['pct']:g}%)", "display": money(best["gratuity"], cfg)},
                   {"label": "Total", "display": money(best["total"], cfg), "bold": True},
                   {"label": cfg["deposit"]["label"], "display": money(best["deposit"], cfg)}],
        options=[{"vehicle_class": o["vehicle_class"], "label": cfg["labels"].get(o["vehicle_class"], o["vehicle_class"]), "seats": o["seats"], "billed_hours": o["billed_hours"],
                  "total": o["total"], "deposit": o["deposit"], "display_total": money(o["total"], cfg)} for o in opts],
    )
    return finish("quote", "ok")


def redraft(req: dict, dec: dict, store: Store) -> str:
    """Rebuild the customer message after a booking id / payment link has been added to the decision."""
    today = datetime.fromisoformat(req["received_at"]).date()
    info = ex.extract(req, today)
    return build_reply(dec, (req.get("from_name") or "there").split()[0], info, store.cfg)
