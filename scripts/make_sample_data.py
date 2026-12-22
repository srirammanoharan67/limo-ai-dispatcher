"""Rebuilds the SAMPLE data for the Indian regions (config JSON + CSVs). Run:  python scripts/make_sample_data.py
All prices, fleet sizes and festival dates are placeholders: edit the CSVs / JSON afterwards with your real numbers."""
import csv
import json
import random
from datetime import datetime, timedelta
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"

# class: (seats, ac, label, chennai hourly, min wd/we/peak, airport flat or None, fleet count)
CLASSES = [
    ("sedan_4_ac",      4,  "yes", "Sedan (4 seats, AC)",                       300, (4, 4, 6), 1200, 4),
    ("suv_7_ac",        7,  "yes", "SUV (7 seats, AC, e.g. Innova)",            500, (4, 4, 6), 1900, 3),
    ("tempo_12_ac",     12, "yes", "Tempo Traveller (12 seats, AC)",            800, (4, 6, 8), 3200, 2),
    ("tempo_12_nonac",  12, "no",  "Tempo Traveller (12 seats, Non-AC)",        680, (4, 6, 8), 2800, 2),
    ("tempo_14_ac",     14, "yes", "Tempo Traveller (14 seats, AC)",            900, (4, 6, 8), 3500, 1),
    ("tempo_14_nonac",  14, "no",  "Tempo Traveller (14 seats, Non-AC)",        760, (4, 6, 8), 3000, 1),
    ("minibus_20_ac",   20, "yes", "Mini bus (20 seats, AC)",                  1400, (4, 6, 8), None, 1),
    ("minibus_20_nonac", 20, "no", "Mini bus (20 seats, Non-AC)",              1150, (4, 6, 8), None, 1),
    ("bus_30_ac",       30, "yes", "Coach (30 seats, AC)",                     1900, (4, 6, 8), None, 1),
    ("bus_30_nonac",    30, "no",  "Coach (30 seats, Non-AC)",                 1550, (4, 6, 8), None, 1),
]

REGIONS = {
 "in_chennai": dict(
    name="Chennai & nearby, India", folder="in_chennai", prefix="IN", biz="Chennai Limo & Cabs", rate_mult=1.0, airport_mult=1.0,
    airport="Chennai International Airport (MAA)", seed=7, city_col="Chennai",
    outside=["bangalore", "bengaluru", "hyderabad", "mumbai", "delhi", "kolkata", "coimbatore", "madurai", "kochi", "mysore", "mysuru", "pune", "goa", "ooty", "pondicherry", "tirupati"],
    areas=[
     {"name": "Chennai", "lat": 13.0827, "lon": 80.2707, "radius_km": 30, "aliases": ["Tambaram", "Avadi", "Ambattur", "Poonamallee", "Pallavaram", "Chromepet", "Guindy", "Anna Nagar", "T Nagar", "Adyar", "Velachery", "Sholinganallur", "Porur", "Thiruvanmiyur", "Kelambakkam", "Medavakkam", "Perungudi", "Nungambakkam", "Kodambakkam", "OMR", "ECR", "Madhavaram", "Red Hills"]},
     {"name": "Chengalpattu", "lat": 12.6819, "lon": 79.9888, "radius_km": 15, "aliases": ["Maraimalai Nagar", "Singaperumal Koil"]},
     {"name": "Mahabalipuram", "lat": 12.6269, "lon": 80.1927, "radius_km": 12, "aliases": ["Mamallapuram"]},
     {"name": "Kanchipuram", "lat": 12.8342, "lon": 79.7036, "radius_km": 12, "aliases": ["Kancheepuram"]},
     {"name": "Sriperumbudur", "lat": 12.9675, "lon": 79.9418, "radius_km": 10, "aliases": []},
     {"name": "Tiruvallur", "lat": 13.1431, "lon": 79.9084, "radius_km": 12, "aliases": ["Thiruvallur"]}],
    peak=[("2026-12-25", "Christmas"), ("2026-12-31", "New Year's Eve"), ("2027-01-01", "New Year's Day"), ("2027-01-13", "Bhogi"),
          ("2027-01-14", "Pongal"), ("2027-01-15", "Mattu Pongal"), ("2027-01-26", "Republic Day"), ("2027-04-14", "Tamil New Year"), ("2027-08-15", "Independence Day")]),
 "in_bangalore": dict(
    name="Bangalore & nearby, India", folder="in_bangalore", prefix="BLR", biz="Bangalore Limo & Cabs", rate_mult=1.05, airport_mult=1.25,
    airport="Kempegowda International Airport (BLR)", seed=11, city_col="Bangalore",
    outside=["chennai", "hyderabad", "mumbai", "delhi", "kolkata", "coimbatore", "madurai", "kochi", "mysore", "mysuru", "pune", "goa", "ooty", "pondicherry", "tirupati"],
    areas=[
     {"name": "Bangalore", "lat": 12.9716, "lon": 77.5946, "radius_km": 30, "aliases": ["Bengaluru", "Koramangala", "Indiranagar", "Jayanagar", "HSR Layout", "Whitefield", "Electronic City", "Marathahalli", "Hebbal", "Yelahanka", "Banashankari", "JP Nagar", "BTM Layout", "Malleshwaram", "Rajajinagar", "Kengeri", "Bommanahalli", "Sarjapur Road", "Bannerghatta Road", "MG Road", "Hennur", "KR Puram", "Mahadevapura"]},
     {"name": "Devanahalli", "lat": 13.2257, "lon": 77.7100, "radius_km": 10, "aliases": ["Kempegowda International Airport", "BLR Airport"]},
     {"name": "Hoskote", "lat": 13.0707, "lon": 77.7982, "radius_km": 10, "aliases": []},
     {"name": "Nelamangala", "lat": 13.0990, "lon": 77.3940, "radius_km": 10, "aliases": []},
     {"name": "Doddaballapur", "lat": 13.2957, "lon": 77.5377, "radius_km": 10, "aliases": []},
     {"name": "Anekal", "lat": 12.7110, "lon": 77.6950, "radius_km": 10, "aliases": ["Attibele"]},
     {"name": "Ramanagara", "lat": 12.7217, "lon": 77.2810, "radius_km": 12, "aliases": ["Bidadi"]}],
    peak=[("2026-11-01", "Kannada Rajyotsava"), ("2026-12-25", "Christmas"), ("2026-12-31", "New Year's Eve"), ("2027-01-01", "New Year's Day"),
          ("2027-01-14", "Makar Sankranti"), ("2027-01-26", "Republic Day"), ("2027-08-15", "Independence Day")]),
}

TRIP_TYPES = [("Wedding", "Wedding"), ("Birthday", "Birthday / family function"), ("Corporate", "Corporate / office trip"),
              ("Airport", "Airport transfer"), ("Tour", "Temple / sightseeing tour"), ("Other", "Other")]


def build(key, r):
    cfg = {
     "key": key, "name": r["name"], "data_dir": r["folder"], "currency": "INR", "symbol": "₹", "money_style": "in", "date_style": "in", "country_code": "91",
     "business": {"name": r["biz"], "whatsapp": "", "email": "", "upi_id": "yourname@upi"},
     "_comment_business": "EDIT: real business name, WhatsApp number (with country code), email and UPI ID. While upi_id says yourname@upi the message says payment details will be shared instead.",
     "surcharge": {"label": "Driver allowance", "pct": 10},
     "deposit": {"label": "Advance to confirm the booking", "standard": 1000, "half_services": [], "half_on_peak": True},
     "peak_saturday_months": [], "balance": {"mode": "trip_day", "text": "The balance is payable on the trip day before pickup."},
     "limits": {"max_passengers": 30, "airport_max_passengers": 14, "big_total": 150000, "hold_hours": 24},
     "airport": {"label": r["airport"], "includes": "Airport transfers are charged at a flat rate, one way."},
     "outstation": "escalate", "strict_trailing_city": False, "outside_words": r["outside"],
     "ask_under21": False, "under21_note": "", "ac_choice": True,
     "hourly_notes": ["Extra time beyond the booked hours is billed at the hourly rate plus driver allowance.", "Tolls, parking and state permit charges are extra unless mentioned in this quote."],
     "conduct_note": "Smoking and drinking alcohol inside the vehicle are not allowed.", "payment_mode": "upi",
     "trip_types": [{"value": v, "label": l} for v, l in TRIP_TYPES], "areas": r["areas"],
     "labels": {c[0]: c[3] for c in CLASSES}}
    json.dump(cfg, open(DATA / "regions" / f"{key}.json", "w", encoding="utf-8"), indent=1, ensure_ascii=False)


def csvs(key, r):
    d = DATA / r["folder"]
    d.mkdir(exist_ok=True)
    rates = []
    for cls, seats, ac, label, hourly, mins, airport, count in CLASSES:
        rates.append([cls, seats, round(hourly * r["rate_mult"]), *mins, round(airport * r["airport_mult"] / 50) * 50 if airport else "", ac])
    with open(d / "rate_card.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow("vehicle_class,seats,hourly_rate,min_hours_weekday,min_hours_weekend,min_hours_peak,airport_flat_rate,ac".split(","))
        w.writerows(rates)
    vehicles, n = [], 1
    for cls, seats, ac, label, hourly, mins, airport, count in CLASSES:
        for _ in range(count):
            vehicles.append((f"V-{r['prefix']}-{n:02d}", cls, label.split(" (")[0], "white", seats, "no", "yes" if airport else "no"))
            n += 1
    with open(d / "vehicles.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow("vehicle_id,vehicle_class,make_model,color,seats,has_bar,airport_ok".split(","))
        w.writerows(vehicles)
    with open(d / "peak_dates.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "name", "type"])
        w.writerows([(a, b, "holiday") for a, b in r["peak"]])
    with open(d / "customers.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow("customer_id,first_name,last_name,email,phone,city,flags,notes".split(","))
        w.writerow([f"C-{r['prefix']}-0001", "Demo", "Blocked", "blocked.sample@example.com", "9000000001", r["city_col"], "blocked", "sample blocked customer for the demo (unpaid damage fee)"])
    random.seed(r["seed"])
    by_v, rows, rate = {}, [], {x[0]: x for x in rates}
    start0 = datetime(2026, 12, 18)
    for i in range(1, 61):
        v = random.choice(vehicles)
        st = (start0 + timedelta(days=random.randint(0, 100))).replace(hour=random.randint(6, 17), minute=random.choice([0, 30]))
        hrs = random.choice([4, 5, 6, 8, 10])
        en = st + timedelta(hours=hrs)
        if any(st < e + timedelta(minutes=30) and en > s - timedelta(minutes=30) for s, e in by_v.get(v[0], [])):
            continue
        by_v.setdefault(v[0], []).append((st, en))
        rows.append([f"B-{r['prefix']}-{i:04d}", f"C-{r['prefix']}-{1000 + i}", v[0], v[1], "other", st.isoformat(timespec="minutes"), en.isoformat(timespec="minutes"),
                     min(v[4], random.randint(2, v[4])), hrs, r["city_col"], round(hrs * rate[v[1]][2] * 1.1, 2), 1000, "confirmed", (st - timedelta(days=12)).isoformat(timespec="minutes")])
    with open(d / "bookings.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow("booking_id,customer_id,vehicle_id,vehicle_class,service_type,start,end,passengers,billed_hours,pickup,total,deposit,status,created_at".split(","))
        w.writerows(rows)
    print(key, len(vehicles), "vehicles,", len(rows), "sample bookings")


if __name__ == "__main__":
    for k, r in REGIONS.items():
        build(k, r)
        csvs(k, r)
    # the Austin brief stays on disk for scoring, but is hidden from the web page
    p = DATA / "regions" / "us_austin.json"
    us = json.loads(p.read_text(encoding="utf-8"))
    us["hidden"] = True
    p.write_text(json.dumps(us, indent=1, ensure_ascii=False), encoding="utf-8")
