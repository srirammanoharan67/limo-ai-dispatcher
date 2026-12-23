"""Customer replies built from the region settings (works offline). app/llm.py can optionally polish the wording."""
from datetime import date, datetime

LABELS = {"date": "the date of the trip", "time": "the pickup time (or flight time for airport trips)",
          "passengers": "how many passengers there will be", "hours": "how many hours you need the vehicle",
          "pickup": "the pickup address (or the address at the other end of the airport trip)"}


def _indian_group(n: int) -> str:
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail, parts = s[:-3], s[-3:], []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def money(n, cfg) -> str:
    n = round(float(n), 2)
    if cfg.get("money_style") == "in":
        whole = int(n)
        frac = f".{int(round((n - whole) * 100)):02d}" if abs(n - whole) > 0.004 else ""
        return f"{cfg['symbol']}{_indian_group(whole)}{frac}"
    return f"{cfg['symbol']}{n:,.2f}"


def _d(iso, cfg):
    d = date.fromisoformat(iso)
    if cfg.get("date_style") == "in":
        return f"{d.strftime('%A')}, {d.day} {d.strftime('%B %Y')}"
    return f"{d.strftime('%A, %B')} {d.day}, {d.year}"


def _hm(h):
    t = datetime.strptime(h, "%H:%M")
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def _payment_line(dec, cfg):
    amount = money(dec["deposit"], cfg)
    if dec.get("pay_link"):
        text = f"To confirm the booking, please pay the advance of {amount} using this secure link:\n{dec['pay_link']}"
        if dec.get("pay_link_full"):
            text += f"\n\nOr, if you prefer, pay the full amount of {money(dec['total'], cfg)} in one go:\n{dec['pay_link_full']}"
        return text
    if cfg.get("payment_mode") == "upi":
        upi = (cfg["business"].get("upi_id") or "").strip()
        if upi and "yourname" not in upi.lower():
            return (f"To confirm the booking, please pay the advance of {amount} to UPI ID {upi} "
                    "and send us the payment screenshot on this chat.")
        return f"To confirm the booking, reply here and we'll share the payment details for the advance of {amount}."
    return "Reply to this message to confirm and we'll send the secure link for the deposit."


def build_reply(dec, first, info, cfg):
    a = dec["action"]
    if a == "ignore":
        return ""
    biz = cfg["business"]["name"]
    head = f"Hi {first},\n\nThanks for contacting {biz}."
    sign = f"\n\nBest regards,\n{biz}"
    if a == "decline" and dec.get("reason") == "fully_booked":
        return (head + " Unfortunately we're fully booked for a vehicle that size at that date and time. If you have "
                "any flexibility on the date or pickup time, reply and we'll check what we have available." + sign)
    if a == "decline" and dec.get("reason") == "no_matching_vehicle_type":
        kind, other = ("AC", "Non-AC") if dec.get("ac") == "ac" else ("Non-AC", "AC")
        return (head + f" Unfortunately we don't have a {kind} vehicle that seats {dec['passengers']} passengers for this trip. "
                f"Please try a {other} vehicle, or reply and we'll suggest the best option." + sign)
    if a == "decline":
        names = [x["name"] for x in cfg["areas"]]
        place = f"{names[0]} and the surrounding area ({', '.join(names[1:])} and {cfg['airport']['label']})"
        return (head + f" Unfortunately we only pick up in {place}, so we can't take this trip. We're sorry we can't "
                "help this time and would love to help if you need a ride from our area." + sign)
    if a == "ask_customer":
        items = "\n".join(f"- {LABELS[m]}" for m in dec["missing"])
        extra = ""
        if "date" in dec["missing"] and info.get("date_past"):
            extra = " The date you gave appears to have already passed, so please double-check it."
        return (head + " We'd be glad to put a quote together. To do that, could you please tell us:\n" + items + extra + sign)
    if a == "escalate" and dec.get("reason") == "outstation_trip":
        return (head + " Outstation trips are priced by distance, so a dispatcher will check the route and come "
                "back to you with a quote shortly." + sign)
    if a == "escalate":
        return (head + " Thanks for your message. A senior dispatcher is going to look at this personally and "
                "will be in touch with you shortly." + sign)
    # ---- quote
    cls = dec.get("vehicle_label") or cfg["labels"].get(dec["vehicle_class"], dec["vehicle_class"])
    airport = info["is_airport"]
    when = f"{_d(dec['date'], cfg)} at {_hm(dec['pickup_time'])}"
    lines = [head, ""]
    if airport:
        lines.append(f"Here is your airport transfer quote for {when} for {dec['passengers']} passenger(s): a {cls}, flat rate one way.")
        if cfg["airport"].get("includes"):
            lines.append(cfg["airport"]["includes"])
    else:
        lines.append(f"Here is your quote for {when}, {dec['passengers']} passenger(s): a {cls} ({dec['billed_hours']} hours).")
        if dec["billed_hours"] > (dec["hours"] or 0):
            lines.append(f"Note: this vehicle has a {dec['billed_hours']}-hour minimum for that day, so that's what we've quoted.")
    if dec.get("pickup"):
        lines.append(f"Pickup: {dec['pickup']}")
    if dec.get("drop"):
        lines.append(f"Drop: {dec['drop']}")
    s = cfg["surcharge"]
    lines += ["",
              f"  Vehicle charge:  {money(dec['vehicle_charge'], cfg)}",
              f"  {s['label']} ({s['pct']:g}%):  {money(dec['gratuity'], cfg)}",
              f"  Total:  {money(dec['total'], cfg)}",
              f"  {cfg['deposit']['label']}:  {money(dec['deposit'], cfg)}" + (" (card, non-refundable)" if cfg.get("payment_mode") != "upi" else ""),
              ""]
    bal = cfg["balance"]
    if bal["mode"] == "days_before":
        if dec["pay_in_full_now"]:
            lines.append("Because your trip is close, the full amount is charged when you book.")
        else:
            lines.append(f"The remaining balance is charged on {_d(dec['balance_due_date'], cfg)}.")
    else:
        lines.append(bal["text"])
    if not airport:
        lines += cfg.get("hourly_notes", [])
    if cfg.get("ask_under21") and (dec["under21"] or dec["service_type"] in ("prom", "homecoming", "quinceanera")):
        lines += ["", cfg["under21_note"]]
    if cfg.get("conduct_note"):
        lines.append(cfg["conduct_note"])
    if dec.get("booking_id"):
        lines += ["", f"Your booking reference: {dec['booking_id']}",
                  f"We are holding this vehicle for you for {cfg['limits'].get('hold_hours', 24)} hours until the advance is paid."]
    lines += ["", _payment_line(dec, cfg)]
    return "\n".join(lines) + sign


def confirmation_reply(
    b,
    cfg,
    kind="advance",
    amount=None,
    balance_link=None,
):
    """Sent when the advance or full amount has been paid."""
    biz = cfg["business"]["name"]
    cls = cfg["labels"].get(b["vehicle_class"], b["vehicle_class"])
    first = (b.get("customer_name") or "there").split()[0]
    paid = amount if amount is not None else (
        b["total"] if kind == "full" else b["deposit"]
    )

    if kind == "full" or paid >= b["total"] - 0.01:
        paid_line = (
            f"Thank you, we have received your full payment of "
            f"{money(paid, cfg)}."
        )
        due_line = "Nothing more is due for this trip."
    else:
        paid_line = (
            f"Thank you, we have received your advance payment of "
            f"{money(paid, cfg)}."
        )
        remaining = money(b["total"] - paid, cfg)

        if balance_link:
            due_line = (
                f"The remaining balance is {remaining}. "
                "Please pay it using the secure link below."
            )
        else:
            due_line = (
                f"The balance of {remaining} is payable on the trip day "
                "before pickup."
            )

    lines = [
        f"Hi {first},",
        "",
        f"{paid_line} Your booking {b['booking_id']} is confirmed.",
        "",
        f"  Date: {_d(b['trip_date'], cfg)} at {_hm(b['trip_time'])}",
        f"  Vehicle: {cls}",
        f"  Passengers: {b['passengers']}",
    ]

    if b.get("pickup"):
        lines.append(f"  Pickup: {b['pickup']}")

    if b.get("drop_loc"):
        lines.append(f"  Drop: {b['drop_loc']}")

    lines += ["", due_line]

    if balance_link:
        lines += [
            "",
            "Remaining balance payment link:",
            balance_link,
        ]

    lines += [
        "",
        "Driver and vehicle details will be shared before the trip.",
        "",
        "Best regards,",
        biz,
    ]

    return "\n".join(lines)