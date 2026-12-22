"""Rule-based extraction of booking details from messy emails, web forms and forwarded chats.
Free, offline and deterministic. An optional LLM (app/llm.py) can fill gaps this layer leaves."""
import difflib
import re
from datetime import date, timedelta

MONTHS = {"january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7,
          "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
          "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8,
          "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
NUMWORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
NUMWORDS.update({"twenty-one": 21, "twenty-two": 22, "twenty-three": 23, "twenty-four": 24,
                 "twenty-five": 25, "thirty": 30, "forty": 40, "fifty": 50})

SERVICE_CITIES = {"austin", "round rock", "cedar park", "leander", "georgetown", "pflugerville", "hutto",
                  "manor", "lakeway", "bee cave", "dripping springs", "buda", "kyle", "san marcos"}
OUTSIDE_WORDS = ["san antonio", "houston", "dallas", "waco", "fort worth"]

_STOP = {"about", "after", "need", "pickup", "going", "there", "thanks", "thank", "hours", "people", "around",
         "roughly", "group", "party", "for", "the", "and", "with", "from", "have", "will", "just", "only"}


def _num(tok):
    tok = tok.lower().strip()
    if tok.isdigit():
        return int(tok)
    return NUMWORDS.get(tok)


# ---------------------------------------------------------------- dates
def _fuzzy_month(word):
    w = word.lower().strip(".")
    if w in MONTHS:
        return MONTHS[w]
    if len(w) < 5 or w in _STOP:
        return None
    m = difflib.get_close_matches(w, [k for k in MONTHS if len(k) >= 5], n=1, cutoff=0.78)
    return MONTHS[m[0]] if m else None


def parse_date(text, today):
    """Returns (date|None, is_past). Handles ISO, m/d/yyyy, m/d, 'Dec 3', 'Tuesday, January 19',
    'this Wednesday' and month typos like 'deecmber'. Year is inferred from the weekday if given."""
    t = text.replace("\u2019", "'")
    low = t.lower()
    if re.search(r"\bday after tomorrow\b", low):
        return today + timedelta(days=2), False
    if re.search(r"\btomorrow\b", low):
        return today + timedelta(days=1), False
    if re.search(r"\btoday\b", low):
        return today, False
    m = re.search(r"\b(20\d\d)-(\d{1,2})-(\d{1,2})\b", low)
    if m:
        return _mk(int(m[1]), int(m[2]), int(m[3]), today, None, explicit_year=True)
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b", low)
    if m:
        y = int(m[3]) + (2000 if int(m[3]) < 100 else 0)
        return _mk(y, int(m[1]), int(m[2]), today, None, explicit_year=True)
    wd = next((i for i, w in enumerate(WEEKDAYS) if re.search(r"\b" + w + r"\b", low)), None)
    m = re.search(r"\b(\d{1,2})/(\d{1,2})\b(?!\s*(?:people|guests))", low)
    if m and int(m[1]) <= 12:
        return _mk(None, int(m[1]), int(m[2]), today, wd)
    for m in re.finditer(r"\b([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!\s*(?::|am|pm|hour|hr|people|guest|passenger|of))", low):
        mon = _fuzzy_month(m[1])
        if mon and 1 <= int(m[2]) <= 31:
            ym = re.match(r",?\s*(20\d\d)", low[m.end():])
            if ym:
                return _mk(int(ym[1]), mon, int(m[2]), today, None, explicit_year=True)
            return _mk(None, mon, int(m[2]), today, wd)
    m = re.search(r"\b(?:this|next|coming)\s+(" + "|".join(WEEKDAYS) + r")\b", low)
    if m:
        target = WEEKDAYS.index(m[1])
        delta = (target - today.weekday()) % 7 or 7
        return today + timedelta(days=delta), False
    return None, False


def _mk(year, month, day, today, weekday, explicit_year=False):
    try:
        if explicit_year:
            d = date(year, month, day)
            return d, d < today
        cands = []
        for y in (today.year, today.year + 1, today.year + 2):
            try:
                cands.append(date(y, month, day))
            except ValueError:
                pass
        if weekday is not None:
            for d in cands:
                if d >= today and d.weekday() == weekday:
                    return d, False
        for d in cands:
            if d >= today:
                # a date with no year that already passed this year is treated as "in the past" only
                # when it is just a few days ago; otherwise it means next year.
                prev = cands[0]
                if d != prev and (today - prev).days <= 30:
                    return prev, True
                return d, False
    except ValueError:
        pass
    return None, False


# ---------------------------------------------------------------- time / hours / people
_TIME = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)", re.I)


def parse_time(text):
    m = _TIME.search(text or "")
    if not m:
        return None
    h, mi, ap = int(m[1]), int(m[2] or 0), m[3].lower()[0]
    if h > 12 or h == 0 or mi > 59:
        return None
    if ap == "p" and h != 12:
        h += 12
    if ap == "a" and h == 12:
        h = 0
    return f"{h:02d}:{mi:02d}"


def parse_hours(text):
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|horus|hous|hurs)\b", text or "", re.I)
    if m:
        return float(m[1])
    t = (text or "").strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        return float(t)
    return None


_NW = "|".join(sorted(NUMWORDS, key=len, reverse=True))
_COUNT = r"(\d{1,3}|" + _NW + r")"
_RANGE = _COUNT + r"(?:\s*(?:-|to|or)\s*" + _COUNT + r")?"


def parse_passengers(text):
    """Returns the *largest* number in a range ('23-25 people' -> 25) so we never under-size the vehicle."""
    t = (text or "").lower()
    pats = [r"(?:group|party) of " + _RANGE,
            _RANGE + r"\s*(?:people|persons?|passengers?|guests|of us|pax|kids|students|adults)\b",
            r"(?:we'll have|we will have|there will be|there are|it's|its|have)\s+" + _RANGE + r"\b(?!\s*(?:am|pm|hours?|hrs?|:))"]
    for p in pats:
        m = re.search(p, t)
        if m:
            vals = [_num(g) for g in m.groups() if g]
            vals = [v for v in vals if v]
            if vals:
                return max(vals)
    if re.fullmatch(r"\s*\d{1,3}\s*", t):
        return int(t)
    return None


# ---------------------------------------------------------------- location
_LOC_PATS = [
    r"(?:pickup from|pick up from|pick-up from|picked up (?:at|from)|picking up (?:at|from)|pick up at|"
    r"dropping off at|drop(?:ping)? off at|drop off at)\s+",
    r"pickup at\s+(?!\d{1,2}(?::\d{2})?\s*[ap]m)",
]
# where the address stops when the customer keeps typing details after it, e.g. "the Buda, 8 hours, for a wedding"
_LOC_STOP = (r",?\s+(?:we'?d|we'll|going|heading|final stop|thanks|thank you)\b"
             r"|,\s*(?=\d+(?:\.\d+)?\s*(?:hours?|hrs?|people|passengers|guests)\b)"
             r"|,\s*(?=\d{1,2}(?:[:.]\d{2})?\s*[ap]m)"
             r"|,?\s+(?=for (?:a|an|my|our|the)\b)|,\s*(?=and\b|with\b|for\b)")


def parse_pickup(text):
    t = (text or "").replace("St. ", "St ").replace("st. ", "st ")
    for p in _LOC_PATS:
        m = re.search(p, t, re.I)
        if m:
            rest = t[m.end():]
            end = re.search(r"[.!?](?:\s|$)", rest)
            loc = rest[: end.start()] if end else rest
            loc = re.split(_LOC_STOP, loc, flags=re.I)[0]
            loc = loc.strip(" ,")
            if loc:
                return loc
    # fallbacks for freer phrasing: a street address, or a named venue ("at the W Austin")
    m = re.search(r"\b\d{2,5}\s+(?:[A-Za-z0-9.'-]+\s+){1,4}(?:St|Street|Ave|Avenue|Blvd|Dr|Drive|Ln|Lane|Rd|Road|Pkwy|Way|Ct|Hwy|Loop|Cir)\b"
                  r"(?:\s+\d+)?(?:,\s*[A-Za-z]+(?: [A-Za-z]+){0,2})?", t)
    if m:
        return m.group(0).strip()
    m = re.search(r"\b(?:at|from)\s+(the\s+(?:[A-Z][\w'\u2019]*\s?){1,4}|(?:[A-Z][\w'\u2019]*\s){1,3}(?:Hotel|Ranch|Mansion|Resort|Inn|House|Cathedral|Gloria))", t)
    if m and not re.search(r"airport|\baus\b", m.group(1), re.I):
        return m.group(1).strip()
    return None


def out_of_area(loc, cfg=None):
    if not loc:
        return False
    outside = cfg["outside_words"] if cfg else OUTSIDE_WORDS
    cities = cfg["_cities"] if cfg else SERVICE_CITIES
    strict = cfg["strict_trailing_city"] if cfg else True
    low = loc.lower()
    if any(w in low for w in outside):
        return True
    parts = [p.strip() for p in low.split(",")]
    # only judge the trailing city when the text really looks like a street address ("1625 Palm Valley Blvd, Fort Worth")
    if strict and len(parts) > 1 and re.search(r"\d", parts[0]):
        city = parts[-1]
        if re.fullmatch(r"[a-z .'-]{3,25}", city) and city not in cities and not re.search(r"\b(tx|texas)\b", city):
            return True
    return False


def detect_ambiguities(text, form=None):
    """Flag explicit alternatives that must be clarified instead of guessing a date/time/duration."""
    form = form or {}
    low = (text or "").lower()
    found = []
    if not str(form.get("date") or "").strip():
        date_matches = list(re.finditer(r"\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|sept|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+\d{1,2}\b|\b\d{1,2}/\d{1,2}(?:/20\d{2})?\b", low))
        weekday_matches = list(re.finditer(r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", low))
        relative_matches = list(re.finditer(r"\b(?:day after tomorrow|tomorrow|today|(?:this|next|coming)\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b", low))
        weekday_only = [m for m in weekday_matches if not any(r.start() <= m.start() < r.end() for r in relative_matches)]
        candidates = sorted(date_matches + relative_matches + weekday_only, key=lambda m: m.start())
        if len(candidates) > 1 and any("or" in low[candidates[i].end():candidates[i + 1].start()] for i in range(len(candidates) - 1)):
            found.append("date")
    if not str(form.get("pickup_time") or "").strip():
        times = list(_TIME.finditer(low))
        if len(times) > 1 and any("or" in low[times[i].end():times[i + 1].start()] for i in range(len(times) - 1)):
            found.append("time")
    if not str(form.get("hours") or "").strip():
        hours = list(re.finditer(r"\b\d+(?:\.\d+)?\s*(?:hours?|hrs?|horus|hous|hurs)\b", low))
        if (len(hours) > 1 and any("or" in low[hours[i].end():hours[i + 1].start()] for i in range(len(hours) - 1))) or \
                re.search(r"\b\d+(?:\.\d+)?\s+or\s+\d+(?:\.\d+)?\s*(?:hours?|hrs?)\b", low):
            found.append("hours")
    if not str(form.get("pickup_location") or "").strip() and re.search(
            r"\b(?:pickup|pick[- ]?up|pick us up)\s+(?:from|at)\s+[^,.;]+?\s+or\s+[^,.;]+", low):
        found.append("pickup")
    return found


# ---------------------------------------------------------------- classification
def detect_service(text, form_event=""):
    low = (text + " " + (form_event or "")).lower()
    rules = [("prom", r"\bprom\b|homecoming"), ("quinceanera", r"quincea"),
             ("bachelorette", r"bachelorette|\bbach\b"), ("airport", r"airport|\baus\b"),
             ("wedding", r"wedding"), ("wine_tour", r"wine|winer|vineyard"),
             ("concert", r"concert|\bshow\b"), ("corporate", r"corporate|company outing|executive|business"),
             ("graduation", r"graduation"), ("birthday", r"birthday|\b\d{2}th\b|turning \d+"),
             ("night_out", r"night out|6th street|girls' night|a night on|night downtown")]
    for name, pat in rules:
        if re.search(pat, low):
            return name
    return "other"


def detect_under21(text):
    low = text.lower().replace("\u2019", "'")
    if re.search(r"\bprom\b|homecoming|quincea|sweet (?:16|sixteen)|graduation", low):
        return True
    for m in re.finditer(r"turning (\d{1,2})\b", low):
        if int(m[1]) < 21:
            return True
    for m in re.finditer(r"'s (\d{1,2})(?:st|nd|rd|th)\b", low):
        if int(m[1]) < 21:
            return True
    m = re.search(r"(?:kids|students|teens|girls|boys|they)(?: are|'re)? (\d{1,2})(?: and (\d{1,2}))?", low)
    if m and any(int(g) < 21 for g in m.groups() if g):
        return True
    return False


_SPAM = r"\bseo\b|bit\.ly|invoice #|low cost|website design|click here|asdf|test test|crypto|loan offer"
_CHANGE = r"change (?:to|my|our)|need to change|move our booking|move my booking|reschedul|cancel|modify (?:my|our)"
_COMPLAINT = r"refund|double charged|charged twice|smell|manager|disappointed|complain|unhappy|damaged|rude driver|never showed"
_BOOKY = r"limo|book|quote|ride|vehicle|transport|pickup|airport|wedding|prom|pricing|availab"


def detect_intent(subject, body, has_fields):
    low = (subject + " " + body).lower()
    if re.search(_SPAM, low):
        return "spam"
    if re.search(_CHANGE, low) and re.search(r"booking|reservation|trip|pickup", low):
        return "change"
    if re.search(_COMPLAINT, low) or re.search(r"charge on my card", low):
        return "complaint"
    if not has_fields and not re.search(_BOOKY, low):
        return "spam"
    return "booking"


# ---------------------------------------------------------------- main entry
def city_outside(city, cfg=None):
    """True when a city typed into the form's city field is outside the service area."""
    cities = cfg["_cities"] if cfg else SERVICE_CITIES
    c = (city or "").strip().lower().replace(", tx", "").replace(" tx", "").replace(", tamil nadu", "").replace(", india", "")
    return bool(c) and c not in cities


def extract(req, today):
    form = req.get("form") or {}
    body = req.get("body") or ""
    subject = req.get("subject") or ""
    text = f"{subject}\n{body}"
    has_fields = bool(form and any(str(form.get(k, "")).strip() for k in ("date", "passengers", "pickup_time")))

    def pick(key, parser):
        v = parser(str(form.get(key, "") or ""))
        return v if v not in (None, "") else parser(body)

    d, past = parse_date(str(form.get("date", "") or ""), today)
    if d is None:
        d, past = parse_date(body, today)
    event = str(form.get("event_type") or "").strip()
    service = detect_service("", event) if event else "other"
    if service == "other":
        service = detect_service(text + " " + str(form.get("message", "")), event)
    is_airport = service == "airport"
    if event.lower() == "airport":
        service, is_airport = "airport", True
    city = str(form.get("pickup_city") or "").strip()
    pickup = (form.get("pickup_location") or "").strip() or parse_pickup(body)
    if pickup and city and city.lower() not in pickup.lower():
        pickup = f"{pickup}, {city}"
    flagged = str(form.get("under21") or "").strip().lower() in ("yes", "true", "1")
    ac = str(form.get("ac") or "").strip().lower()
    return {
        "intent": detect_intent(subject, body, has_fields),
        "ambiguities": detect_ambiguities(text + " " + str(form.get("message", "")), form),
        "service_type": service,
        "is_airport": is_airport,
        "date": d, "date_past": past,
        "time": pick("pickup_time", parse_time),
        "passengers": pick("passengers", parse_passengers),
        "hours": None if is_airport else pick("hours", parse_hours),
        "pickup": pickup or None,
        "city": city or None,
        "ac": ac if ac in ("ac", "nonac") else None,
        "dest_city": str(form.get("drop_city") or form.get("dest_city") or "").strip() or None,
        "drop": str(form.get("drop_location") or "").strip() or None,
        "under21": flagged or detect_under21(text + " " + str(form.get("message", "")) + " " + event),
    }
