import json
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from app import extract as ex
from app.data import load_store
from app.engine import decide, day_type, deposit_for
from app.llm import LLM

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 11, 20)
S = load_store()


def req(body, **kw):
    r = {"request_id": "T", "channel": "email", "received_at": "2026-11-20T09:00", "from_name": "Sam Test",
         "from_email": "sam.test@example.com", "from_phone": "", "subject": "", "body": body, "form": None}
    r.update(kw)
    return r




def test_parsing_messy_text():
    assert ex.parse_date("show on deecmber 16", TODAY)[0] == date(2026, 12, 16)
    assert ex.parse_date("Tuesday, January 19", TODAY)[0] == date(2027, 1, 19)
    assert ex.parse_date("this Wednesday", date(2026, 11, 22))[0] == date(2026, 11, 25)
    assert ex.parse_passengers("There will be 23-25 people") == 25
    assert ex.parse_passengers("eight of us") == 8
    assert ex.parse_time("Thinking 6:30pm pickup") == "18:30"
    assert ex.parse_time("7:75 PM") is None
    assert ex.parse_pickup(
        "Need pickup at 5pm. Pickup from Taj Coromandel, Chennai. About 4 hrs."
    ) == "Taj Coromandel, Chennai"


def test_policy_actions():
    assert decide(req("Spam: Cheap SEO services at very low cost."))["action"] == "ignore"

    assert decide(
        req("I need to change the pickup time on my booking to 2pm.")
    )["action"] == "escalate"

    assert decide(
        chennai(pickup_city="Coimbatore")
    )["action"] == "decline"

    assert decide(
        req("Limo for a concert on 12/9/2026, 40 people, 6pm, pickup from Taj Coromandel, Chennai. 4 hours.")
    )["action"] == "escalate"

    assert decide(
        req("Need a limo on 12/9/2026.")
    )["action"] == "ask_customer"


def test_llm_fills_gaps_and_guards_numbers(monkeypatch):
    llm = LLM("k", "http://x", "m")

    replies = iter([
        '{"date":"2026-12-09","pickup_time":"14:00","passengers":2,"hours":6,"pickup":"Taj Coromandel, Chennai"}',
        "Your total is 999999. Please pay immediately."
    ])

    monkeypatch.setattr(
        llm, "_chat",
        lambda *a, **k: next(replies)
    )

    d = decide(
        req(
            "Need a wedding ride on December 9, 2026 at 2pm "
            "for 2 passengers for 6 hours, pickup at Taj Coromandel, Chennai"
        ),
        llm=llm
    )

    assert d["action"] == "quote"
    assert d["total"] > 0
    assert "999999" not in d["draft_reply"]


def test_llm_does_not_invent_missing_trip_details(monkeypatch):
    llm = LLM("k", "http://x", "m")
    monkeypatch.setattr(llm, "_chat", lambda *a, **k: '{"date":"2027-06-15","pickup_time":"14:00","passengers":2,"hours":6,"pickup":"Taj Coromandel"}')
    d = decide(req("Need a ride for our wedding, see you soon"), llm=llm)
    assert d["action"] == "ask_customer"
    assert set(d["missing"]) >= {"date", "time", "passengers", "pickup", "hours"}

def test_api():
    from app.main import app

    c = TestClient(app)

    assert c.get("/api/health").json()["ok"]

    r = c.post(
        "/api/decide",
        json={
            "region": "in_chennai",
            "received_at": "2026-12-18T10:00",
            "form": chennai()["form"]
        }
    )

    assert r.status_code == 200
    assert r.json()["action"] == "quote"

    assert c.post(
        "/api/decide",
        json={"body": ""}
    ).status_code == 422


# ------------------------------------------------------------------ India / Chennai region + new features
from app.regions import load_region, locate
from app.replies import money
from app.share import contact_links

CH = load_region("in_chennai")


def chennai(**form):
    base = {"event_type": "Wedding", "date": "2027-06-15", "pickup_time": "7:00 AM", "passengers": "20", "hours": "8",
            "pickup_location": "Taj Coromandel, Nungambakkam", "pickup_city": "Chennai", "dest_city": "", "under21": "no", "ac": "ac"}
    base.update(form)
    return req("Web form booking request", region="in_chennai", form=base, from_phone="98765 43210",
               from_name="Meena Iyer", from_email="meena@example.com", received_at="2026-12-18T10:00")


def test_chennai_quote_in_rupees():
    d = decide(chennai())
    assert d["action"] == "quote" and d["vehicle_class"] == "minibus_20_ac"
    assert d["total"] == 12320 and d["deposit"] == 1000           # 8h x 1400 x 1.10
    assert "₹12,320" in d["draft_reply"] and "Driver allowance" in d["draft_reply"]
    assert "yourname@upi" not in d["draft_reply"]                   # placeholder UPI id is never shown to customers
    assert "alcohol is not allowed on board when anyone under 21" not in d["draft_reply"]


def test_chennai_outstation_and_outside_area():
    assert decide(chennai(dest_city="Bangalore", passengers="6"))["reason"] == "outstation_trip"
    assert decide(chennai(dest_city="Mahabalipuram", passengers="6"))["action"] == "quote"
    assert decide(chennai(pickup_city="Coimbatore"))["action"] == "decline"
    assert decide(chennai(pickup_city="Tambaram", passengers="3"))["action"] == "quote"      # suburb alias is in area


def test_chennai_airport_and_blocked_customer():
    d = decide(chennai(event_type="Airport", passengers="3", hours=""))
    assert d["action"] == "quote" and d["vehicle_class"] == "sedan_4_ac" and d["total"] == 1320   # 1200 flat + 10%
    b = chennai()
    b["from_email"] = "blocked.sample@example.com"
    assert decide(b)["reason"] == "blocked_customer"


def test_location_check():
    ch = locate(13.0827, 80.2707)

    assert ch["region"] == "in_chennai"
    assert ch["in_service_area"]

    assert locate(12.9249, 80.1000)["in_service_area"]

    far = locate(17.3850, 78.4867)
    assert not far["in_service_area"]
    assert far["nearest"]["km"] > 300

    blr = locate(12.9716, 77.5946)

    assert blr["in_service_area"]
    assert blr["region"] == "in_bangalore"

    assert locate(13.2000, 77.7066)["city"] == "Devanahalli"

def test_money_and_share_links():
    assert money(1234567, CH) == "₹12,34,567" and money(950, CH) == "₹950" and money(1320.5, CH) == "₹1,320.50"
    d = decide(chennai())
    links = contact_links(chennai(), d, CH)
    assert links["whatsapp"].startswith("https://wa.me/919876543210?text=") and links["whatsapp_has_number"]
    assert links["email"].startswith("mailto:meena@example.com?subject=")


def test_api_regions_and_locate():
    from app.main import app
    c = TestClient(app)
    keys = [r["key"] for r in c.get("/api/regions").json()]
    assert keys == ["in_bangalore", "in_chennai"]                              # Austin is hidden from the page
    assert c.get("/api/locate", params={"lat": 13.08, "lon": 80.27}).json()["in_service_area"] is True
    assert c.get("/api/locate", params={"lat": 999, "lon": 0}).status_code == 422
    r = c.post("/api/decide", json={"region": "in_chennai", "from_phone": "9876543210", "received_at": "2026-12-18T10:00",
               "form": chennai()["form"]})
    assert r.status_code == 200 and r.json()["links"]["whatsapp"].startswith("https://wa.me/91")
    assert c.post("/api/decide", json={"region": "nowhere", "body": "hi"}).status_code == 422


# ------------------------------------------------------------------ auto-booking, holds, delivery, owner tools
import pytest


@pytest.fixture()
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKINGS_DB", str(tmp_path / "b.db"))
    monkeypatch.setenv("ADMIN_KEY", "secret-key")
    from app import main, notify, payments
    sent = []
    monkeypatch.setattr(notify, "send_email", lambda to, sub, body, name: sent.append(("email", to, body)) or {"status": "sent", "detail": to})
    monkeypatch.setattr(notify, "send_whatsapp", lambda d, body: sent.append(("wa", d, body)) or {"status": "sent", "detail": "+" + d})
    monkeypatch.setattr(payments, "create_payment_links", lambda cfg, bid, dep, tot, *a: {
        "adv": {"url": "https://rzp.io/i/ADV", "id": "plink_adv"}, "full": {"url": "https://rzp.io/i/FULL", "id": "plink_full"}})
    cancelled = []
    monkeypatch.setattr(payments, "cancel_link", lambda lid: cancelled.append(lid))
    monkeypatch.setattr(main, "_cancelled", cancelled, raising=False)
    main._send_hits.clear()
    main._hits.clear()
    return TestClient(main.app), sent


def book_payload(**over):
    f = chennai()["form"]
    f.update(drop_location="Chennai Central Railway Station", drop_city="")
    p = {"region": "in_chennai", "from_name": "Meena Iyer", "from_email": "meena@example.com", "from_phone": "98765 43210",
         "received_at": "2026-12-18T10:00", "form": f, "auto_send": True}
    p.update(over)
    return p


def test_auto_send_books_pays_and_notifies(api):
    c, sent = api
    d = c.post("/api/decide", json=book_payload()).json()
    assert d["action"] == "quote" and d["booking_id"].startswith("IN-")
    assert d["pay_link"] == "https://rzp.io/i/ADV" and d["pay_link_full"] == "https://rzp.io/i/FULL"
    assert d["delivery"]["whatsapp"]["status"] == "sent"
    assert "https://rzp.io/i/ADV" in d["draft_reply"] and "https://rzp.io/i/FULL" in d["draft_reply"] and d["booking_id"] in d["draft_reply"]
    assert "Drop: Chennai Central Railway Station" in d["draft_reply"]
    assert {k for k, _, _ in sent} == {"email", "wa"} and sent[0][1] in ("919876543210", "meena@example.com")


def test_not_eligible_sends_nothing(api):
    c, sent = api
    d = c.post("/api/decide", json=book_payload(form={**chennai()["form"], "pickup_city": "Coimbatore"})).json()
    assert d["action"] == "decline" and "booking_id" not in d and sent == []
    d = c.post("/api/decide", json=book_payload(auto_send=False)).json()       # box not ticked: quote only, no booking
    assert d["action"] == "quote" and "booking_id" not in d and sent == []



def test_unpaid_booking_holds_the_vehicle(api):
    c, _ = api

    first = c.post(
        "/api/decide",
        json=book_payload(
            form={
                **chennai()["form"],
                "passengers": "28",
                "drop_location": "Chennai Central Railway Station",
            },
        ),
    ).json()

    assert first["vehicle_class"] == "bus_30_ac"

    second = c.post(
        "/api/decide",
        json=book_payload(
            from_email="other@example.com",
            from_phone="9000000009",
            form={
                **chennai()["form"],
                "passengers": "28",
                "drop_location": "Chennai Central Railway Station",
            },
        ),
    ).json()

    assert second["action"] == "decline"
    assert second["reason"] == "fully_booked"


def test_owner_marks_paid_once_and_customer_is_told_once(api):  # manual option for UPI / bank transfers
    c, sent = api
    bid = c.post("/api/decide", json=book_payload()).json()["booking_id"]
    sent.clear()
    assert c.post(f"/api/bookings/{bid}/mark-paid").status_code == 401
    assert c.post(f"/api/bookings/{bid}/mark-paid", headers={"X-Admin-Key": "wrong"}).status_code == 401
    headers = {"X-Admin-Key": "secret-key"}
    r = c.post(f"/api/bookings/{bid}/mark-paid", headers=headers).json()
    assert r["status"] == "confirmed" and r["already_confirmed"] is False
    assert any("is confirmed" in body for _, _, body in sent)
    sent.clear()
    duplicate = c.post(f"/api/bookings/{bid}/mark-paid", headers=headers).json()
    assert duplicate["status"] == "confirmed" and duplicate["already_confirmed"] is True
    assert duplicate["delivery"] is None and sent == []
    assert c.get("/api/bookings", headers=headers).json()[0]["status"] == "confirmed"

def test_owner_manually_marks_balance_paid(api, monkeypatch):
    import hashlib
    import hmac
    from app import bookings, payments

    c, sent = api
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", "whsec")

    monkeypatch.setattr(
        payments,
        "create_balance_payment_link",
        lambda cfg, bid, balance, *args, **kwargs: {
            "url": "https://rzp.io/i/BALANCE",
            "id": "plink_balance",
        },
    )

    bid = c.post(
        "/api/decide",
        json=book_payload(),
    ).json()["booking_id"]

    booking = bookings.get(bid)

    # Simulate successful advance payment.
    body = json.dumps({
        "event": "payment_link.paid",
        "payload": {
            "payment_link": {
                "entity": {
                    "id": "plink_adv",
                    "reference_id": f"{bid}-A",
                    "amount": int(booking["deposit"] * 100),
                    "amount_paid": int(booking["deposit"] * 100),
                    "status": "paid",
                }
            }
        },
    }).encode()

    signature = hmac.new(
        b"whsec",
        body,
        hashlib.sha256,
    ).hexdigest()

    advance = c.post(
        "/api/razorpay-webhook",
        content=body,
        headers={"X-Razorpay-Signature": signature},
    )

    assert advance.status_code == 200

    updated = bookings.get(bid)
    assert updated["payment_status"] == "balance_pending"
    assert updated["balance_due"] == 11320

    # Owner authentication is required.
    assert c.post(
        f"/api/bookings/{bid}/mark-paid?kind=balance"
    ).status_code == 401

    headers = {"X-Admin-Key": "secret-key"}

    # Owner manually marks the balance as paid.
    response = c.post(
        f"/api/bookings/{bid}/mark-paid?kind=balance",
        headers=headers,
    )

    assert response.status_code == 200

    updated = bookings.get(bid)

    assert updated["status"] == "confirmed"
    assert updated["payment_status"] == "paid"
    assert updated["balance_paid_amount"] == 11320
    assert updated["balance_due"] == 0
    assert updated["paid_amount"] == 12320

def test_send_limits_stop_spam(api):
    c, _ = api

    codes = [
        c.post(
            "/api/decide",
            json=book_payload(
                from_email=f"u{i}@example.com",
                from_phone=f"90000000{i:02d}",
                form={
                    **chennai()["form"],
                    "date": f"2027-06-{10 + i}",
                    "passengers": "3",
                    "drop_location": "Chennai Central Railway Station",
                },
            ),
        ).status_code
        for i in range(7)
    ]

    assert codes[:5] == [200] * 5
    assert 429 in codes[5:]


def test_trip_types_and_drop_outstation(api):
    c, _ = api
    regs = {r["key"]: r for r in c.get("/api/regions").json()}
    for k in ("in_chennai", "in_bangalore"):
        labels = [t["label"] for t in regs[k]["trip_types"]]
        assert "Quinceañera" not in labels and "Prom" not in labels and "Airport transfer" in labels
        assert regs[k]["ac_choice"] is True
    d = c.post("/api/decide", json=book_payload(auto_send=False, form={**chennai()["form"], "drop_location": "Majestic", "drop_city": "Bangalore"})).json()
    assert d["reason"] == "outstation_trip"


def test_ac_vs_nonac_pricing():
    ac = decide(chennai(passengers="10", ac="ac"))
    non = decide(chennai(passengers="10", ac="nonac"))
    assert ac["vehicle_class"] == "tempo_12_ac" and non["vehicle_class"] == "tempo_12_nonac"
    assert non["total"] < ac["total"] and "Non-AC" in non["draft_reply"]       # 8h x 680 x 1.1 vs 8h x 800 x 1.1


def test_bangalore_region_and_airport():
    b = chennai(pickup_city="Whitefield", pickup_location="ITPL Main Road", event_type="Airport", passengers="2", hours="")
    b["region"] = "in_bangalore"
    d = decide(b)
    assert d["action"] == "quote" and d["vehicle_class"] == "sedan_4_ac" and d["total"] > 1320   # BLR airport flat rate is higher
    assert decide({**chennai(), "region": "in_bangalore"})["action"] == "decline"                # Chennai pickup is outside Bangalore's area


def test_webhook_confirms_once_and_checks_payment_link(api, monkeypatch):
    import hashlib, hmac
    from app import bookings
    c, sent = api
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", "whsec")
    bid = c.post("/api/decide", json=book_payload()).json()["booking_id"]
    saved = next(b for b in bookings.list_all() if b["booking_id"] == bid)
    sent.clear()

    def webhook(link_id, amount):
        body = json.dumps({"event": "payment_link.paid", "payload": {"payment_link": {"entity": {
            "id": link_id, "reference_id": f"{bid}-A", "amount": int(amount * 100),
            "amount_paid": int(amount * 100), "status": "paid"}}}}).encode()
        sig = hmac.new(b"whsec", body, hashlib.sha256).hexdigest()
        return c.post("/api/razorpay-webhook", content=body, headers={"X-Razorpay-Signature": sig})

    assert webhook("wrong_link", saved["deposit"]).json()["found"] is False
    assert webhook("plink_adv", saved["deposit"] + 1).json()["found"] is False
    assert webhook("plink_adv", saved["deposit"]).json()["confirmed"] is True
    first_delivery_count = len(sent)
    duplicate = webhook("plink_adv", saved["deposit"]).json()
    assert duplicate["already_confirmed"] is True and duplicate["confirmed"] is False
    assert len(sent) == first_delivery_count
    texts = [t for _, _, t in sent]
    assert any(
    "advance payment of ₹1,000" in t
    and "is confirmed" in t
    and "balance of" in t
    for t in texts
)
    assert "plink_full" in __import__("app.main", fromlist=["x"])._cancelled            # the other link is switched off
    assert c.get("/api/bookings", headers={"X-Admin-Key": "secret-key"}).json()[0]["status"] == "confirmed"

def test_advance_payment_creates_and_completes_balance_payment(api, monkeypatch):
    import hashlib
    import hmac
    from app import bookings, payments

    c, sent = api
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", "whsec")

    created_balance_links = []

    def fake_balance_link(cfg, bid, balance, *args, **kwargs):
        created_balance_links.append((bid, balance))
        return {
            "url": "https://rzp.io/i/BALANCE",
            "id": "plink_balance",
        }

    monkeypatch.setattr(
        payments,
        "create_balance_payment_link",
        fake_balance_link,
    )

    bid = c.post(
        "/api/decide",
        json=book_payload(),
    ).json()["booking_id"]

    booking = bookings.get(bid)
    assert booking is not None

    def webhook(tag, link_id, amount):
        body = json.dumps({
            "event": "payment_link.paid",
            "payload": {
                "payment_link": {
                    "entity": {
                        "id": link_id,
                        "reference_id": f"{bid}-{tag}",
                        "amount": int(amount * 100),
                        "amount_paid": int(amount * 100),
                        "status": "paid",
                    }
                }
            },
        }).encode()

        signature = hmac.new(
            b"whsec",
            body,
            hashlib.sha256,
        ).hexdigest()

        return c.post(
            "/api/razorpay-webhook",
            content=body,
            headers={"X-Razorpay-Signature": signature},
        )

    # Step 1: Customer pays the advance.
    advance_result = webhook(
        "A",
        "plink_adv",
        booking["deposit"],
    )

    assert advance_result.status_code == 200
    assert advance_result.json()["confirmed"] is True

    # Step 2: The exact remaining balance gets its own link.
    updated = bookings.get(bid)

    assert updated["status"] == "confirmed"
    assert updated["payment_status"] == "balance_pending"
    assert updated["advance_paid_amount"] == 1000
    assert updated["balance_due"] == 11320
    assert updated["link_id_balance"] == "plink_balance"
    assert updated["pay_link_balance"] == "https://rzp.io/i/BALANCE"

    assert created_balance_links == [(bid, 11320)]

    # Step 3: Customer pays the balance.
    balance_result = webhook(
        "B",
        "plink_balance",
        11320,
    )

    assert balance_result.status_code == 200

    updated = bookings.get(bid)

    assert updated["status"] == "confirmed"
    assert updated["payment_status"] == "paid"
    assert updated["balance_paid_amount"] == 11320
    assert updated["balance_due"] == 0
    assert updated["paid_amount"] == 12320

    # Step 4: A duplicate balance notification must not resend messages.
    sent_count = len(sent)

    duplicate = webhook(
        "B",
        "plink_balance",
        11320,
    )

    assert duplicate.status_code == 200
    assert len(sent) == sent_count
def test_balance_payment_rejects_wrong_link_and_amount(api, monkeypatch):
    import hashlib
    import hmac
    from app import bookings, payments

    c, sent = api
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", "whsec")

    monkeypatch.setattr(
        payments,
        "create_balance_payment_link",
        lambda cfg, bid, balance, *args, **kwargs: {
            "url": "https://rzp.io/i/BALANCE",
            "id": "plink_balance",
        },
    )

    bid = c.post(
        "/api/decide",
        json=book_payload(),
    ).json()["booking_id"]

    booking = bookings.get(bid)

    def webhook(tag, link_id, amount):
        body = json.dumps({
            "event": "payment_link.paid",
            "payload": {
                "payment_link": {
                    "entity": {
                        "id": link_id,
                        "reference_id": f"{bid}-{tag}",
                        "amount": int(amount * 100),
                        "amount_paid": int(amount * 100),
                        "status": "paid",
                    }
                }
            },
        }).encode()

        signature = hmac.new(
            b"whsec",
            body,
            hashlib.sha256,
        ).hexdigest()

        return c.post(
            "/api/razorpay-webhook",
            content=body,
            headers={"X-Razorpay-Signature": signature},
        )

    # First, pay the advance correctly.
    advance = webhook("A", "plink_adv", booking["deposit"])
    assert advance.status_code == 200

    updated = bookings.get(bid)
    assert updated["payment_status"] == "balance_pending"

    # Wrong balance link ID must be rejected.
    wrong_link = webhook("B", "wrong_link", 11320)
    assert wrong_link.status_code == 200
    assert wrong_link.json()["found"] is False

    # Wrong balance amount must also be rejected.
    wrong_amount = webhook("B", "plink_balance", 11321)
    assert wrong_amount.status_code == 200
    assert wrong_amount.json()["found"] is False

    # Neither invalid payment should change the booking.
    updated = bookings.get(bid)

    assert updated["status"] == "confirmed"
    assert updated["payment_status"] == "balance_pending"
    assert updated["balance_due"] == 11320
    assert updated["balance_paid_amount"] == 0
# ------------------------------------------------------------------ Setup page (writes the .env file, test buttons)
def test_setup_saves_settings_and_tests_channels(tmp_path, monkeypatch):
    import os
    monkeypatch.setenv("ENV_FILE", str(tmp_path / ".env"))
    from app import main, notify
    for k in ("SMTP_USER", "SMTP_PASSWORD", "SMTP_HOST", "WHATSAPP_PROVIDER", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_WHATSAPP_FROM"):
        monkeypatch.delenv(k, raising=False)
    c = TestClient(main.app)
    assert c.get("/setup").status_code == 200
    r = c.post("/api/setup/save", json={"SMTP_HOST": "smtp.gmail.com", "SMTP_PORT": "587", "SMTP_USER": "me@gmail.com",
                                       "SMTP_PASSWORD": "abcd efgh ijkl mnop", "WHATSAPP_PROVIDER": "twilio", "TWILIO_ACCOUNT_SID": "AC123",
                                       "TWILIO_AUTH_TOKEN": "tok", "TWILIO_WHATSAPP_FROM": "+14155238886", "NOT_ALLOWED": "x"})
    assert r.status_code == 200 and "NOT_ALLOWED" not in r.json()["saved"]
    assert r.json()["channels"]["email"] is True and r.json()["channels"]["whatsapp"] == "twilio"
    text = (tmp_path / ".env").read_text()
    assert "SMTP_PASSWORD=abcdefghijklmnop" in text and "NOT_ALLOWED" not in text            # spaces removed from the app password
    st = c.get("/api/setup/status").json()["values"]
    assert st["SMTP_PASSWORD"] == {"set": True, "value": ""} and st["SMTP_USER"]["value"] == "me@gmail.com"   # secrets never sent back
    c.post("/api/setup/save", json={"SMTP_PASSWORD": "", "SMTP_USER": "me2@gmail.com"})                        # empty secret = keep
    assert os.getenv("SMTP_PASSWORD") == "abcdefghijklmnop" and os.getenv("SMTP_USER") == "me2@gmail.com"
    sent = []
    monkeypatch.setattr(notify, "send_email", lambda to, sub, body, name: sent.append(to) or {"status": "sent", "detail": to})
    monkeypatch.setattr(notify, "send_whatsapp", lambda d, body: sent.append(d) or {"status": "sent", "detail": "+" + d})
    assert c.post("/api/setup/test-email", json={}).json()["status"] == "sent" and sent[-1] == "me2@gmail.com"
    assert c.post("/api/setup/test-whatsapp", json={"phone": "98765 43210"}).json()["status"] == "sent" and sent[-1] == "919876543210"


def test_setup_is_blocked_from_other_computers(monkeypatch):
    from app import main
    c = TestClient(main.app)
    assert c.get("/api/setup/status", headers={"x-forwarded-for": "203.0.113.5"}).status_code == 403      # e.g. when deployed online
    assert c.post("/api/setup/save", json={"ADMIN_KEY": "x"}, headers={"x-forwarded-for": "203.0.113.5"}).status_code == 403
    assert c.get("/api/health", headers={"x-forwarded-for": "203.0.113.5"}).json()["setup_available"] is False


# ------------------------------------------------------------------ deployment-ready email (HTTPS), owner copy, privacy of public replies
def test_brevo_email_goes_over_https(monkeypatch):
    from app import notify
    monkeypatch.setenv("BREVO_API_KEY", "k123")
    monkeypatch.setenv("BREVO_SENDER_EMAIL", "me@gmail.com")
    calls = []

    class Ok:
        def raise_for_status(self):
            pass
    monkeypatch.setattr(notify.httpx, "post", lambda url, **kw: calls.append((url, kw)) or Ok())
    r = notify.send_email("cust@example.com", "Hi", "Body", "Chennai Limo")
    assert r["status"] == "sent" and calls[0][0] == "https://api.brevo.com/v3/smtp/email"       # port 443, allowed on free hosting
    assert calls[0][1]["headers"]["api-key"] == "k123" and calls[0][1]["json"]["to"] == [{"email": "cust@example.com"}]
    assert calls[0][1]["json"]["sender"]["email"] == "me@gmail.com" and notify.channels_status()["email"] is True


def test_owner_does_not_get_routine_copy_for_normal_booking(api, monkeypatch):
    c, sent = api
    monkeypatch.setenv("OWNER_EMAIL", "owner@example.com")

    bid = c.post("/api/decide", json=book_payload()).json()["booking_id"]

    owner = [
        body
        for kind, to, body in sent
        if kind == "email" and to == "owner@example.com"
    ]

    customer = [
        body
        for kind, to, body in sent
        if kind == "email" and to != "owner@example.com"
    ]

    assert owner == []
    assert customer
    assert any(bid in body for body in customer)

def test_public_reply_hides_internal_details(api, monkeypatch):
    c, sent = api
    blocked = book_payload(from_email="blocked.sample@example.com")
    d = c.post("/api/decide", json=blocked).json()
    assert d["action"] == "escalate" and d["reason"] == "needs_review"             # not "blocked_customer"
    assert "internal_note" not in d and "customer_flags" not in d and sent == []
    from app import notify
    monkeypatch.setattr(notify, "send_email", lambda *a: {"status": "failed", "detail": "401 key sk-SECRET-123 rejected"})

    d = c.post(
        "/api/decide",
        json=book_payload(
            from_email="x@example.com",
            from_phone="9111111111",
            form={
                **chennai()["form"],
                "passengers": "3",
                "date": "2027-07-01",
                "drop_location": "Chennai Central Railway Station",
            },
        ),
    ).json()

    assert d["delivery"]["email"]["status"] == "failed"
    assert "SECRET" not in json.dumps(d)



# ------------------------------------------------------------------ automatic booking needs an email; payments are detected by themselves; owner page
def test_quote_without_email_does_not_book(api):
    c, sent = api
    p = book_payload(from_email="", form=chennai()["form"])
    d = c.post("/api/decide", json=p).json()
    assert d["action"] == "quote" and d["needs_email"] is True and "booking_id" not in d and sent == []


def test_email_is_sent_automatically_with_the_draft(api):
    c, sent = api
    d = c.post("/api/decide", json=book_payload()).json()
    mails = [(to, body) for kind, to, body in sent if kind == "email"]
    assert mails and mails[0][0] == "meena@example.com"
    assert mails[0][1] == d["draft_reply"] and d["delivery"]["email"]["status"] == "sent"      # the same draft the page shows


def test_paid_links_confirm_bookings_automatically(api, monkeypatch):
    from app import main, payments
    c, sent = api
    bid = c.post("/api/decide", json=book_payload()).json()["booking_id"]
    sent.clear()
    assert main.check_payments() == 0                                                         # nothing paid yet (links still open)
    monkeypatch.setattr(payments, "fetch_link", lambda lid: {"status": "paid", "amount_paid": 1000.0} if lid == "plink_adv" else {"status": "created", "amount_paid": 0})
    assert main.check_payments() == 1
    assert c.get("/api/bookings", headers={"X-Admin-Key": "secret-key"}).json()[0]["status"] == "confirmed"
    assert any("advance payment of ₹1,000" in body for _, _, body in sent)
    assert "plink_full" in main._cancelled                                                    # the other link is switched off
    assert main.check_payments() == 0                                                         # not confirmed twice


def test_owner_page_and_password(api):
    c, _ = api
    assert c.get("/owner").status_code == 200
    assert c.post("/api/payments/check").status_code == 401
    assert c.post("/api/payments/check", headers={"X-Admin-Key": "secret-key"}).json() == {"confirmed": 0, "needs_review": 0}
    assert c.get("/api/bookings", headers={"X-Admin-Key": "nope"}).status_code == 401


def test_duplicate_submission_reuses_existing_booking_without_resending(api):
    c, sent = api
    first = c.post("/api/decide", json=book_payload()).json()
    assert first["booking_id"]
    sent.clear()
    second = c.post("/api/decide", json=book_payload()).json()
    assert second["booking_id"] == first["booking_id"]
    assert second["total"] == first["total"] and second["vehicle_class"] == first["vehicle_class"]
    assert second["delivery"]["email"]["status"] == "skipped"
    assert sent == []
    assert len(c.get("/api/bookings", headers={"X-Admin-Key": "secret-key"}).json()) == 1


def test_owner_can_retry_a_failed_customer_email(api):
    c, sent = api
    booking = c.post("/api/decide", json=book_payload()).json()
    bid = booking["booking_id"]
    headers = {"X-Admin-Key": "secret-key"}
    result = c.post(f"/api/bookings/{bid}/resend-email", headers=headers)
    assert result.status_code == 200
    assert result.json()["email"]["status"] == "sent"
    assert any(row[0] == "email" for row in sent)


def test_razorpay_webhook_signature_and_duplicate_delivery(api, monkeypatch):
    import hashlib
    import hmac
    import json
    c, sent = api
    from app import main
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", "webhook-secret")
    booking = c.post("/api/decide", json=book_payload()).json()
    bid = booking["booking_id"]
    sent.clear()
    event = {"event": "payment_link.paid", "payload": {"payment_link": {"entity": {
        "reference_id": f"{bid}-A", "id": "plink_adv", "amount_paid": int(booking["deposit"] * 100), "status": "paid"}}}}
    raw = json.dumps(event).encode()
    signature = hmac.new(b"webhook-secret", raw, hashlib.sha256).hexdigest()
    headers = {"X-Razorpay-Signature": signature, "Content-Type": "application/json"}
    first = c.post("/api/razorpay-webhook", content=raw, headers=headers)
    assert first.status_code == 200 and first.json()["confirmed"] is True
    assert any("is confirmed" in row[2] for row in sent)
    sent.clear()
    second = c.post("/api/razorpay-webhook", content=raw, headers=headers)
    assert second.status_code == 200 and second.json()["already_confirmed"] is True
    assert sent == []
    bad = c.post("/api/razorpay-webhook", content=raw, headers={"X-Razorpay-Signature": "bad"})
    assert bad.status_code == 401


def test_payment_confirmation_rejects_wrong_amount_and_link(api):
    c, _ = api
    from app import bookings
    booking = c.post("/api/decide", json=book_payload()).json()
    bid = booking["booking_id"]
    wrong, _, newly = bookings.mark_paid(bid, "advance", 1, expected_link_id="plink_adv")
    assert wrong is None and newly is False
    wrong_link, _, newly = bookings.mark_paid(bid, "advance", booking["deposit"], expected_link_id="wrong-link")
    assert wrong_link is None and newly is False
    current = bookings.get(bid)
    assert current["status"] == "awaiting_payment"


def test_conflicting_dates_times_and_hours_are_asked_not_guessed():
    from app.engine import decide
    ambiguous = req("Need a limo on June 10 or June 12 at 6 PM or 7 PM for 4 or 6 hours, group of 8, pickup at Taj Coromandel",
                    region="in_chennai", received_at="2026-12-18T10:00")
    result = decide(ambiguous)
    assert result["action"] == "ask_customer"
    assert set(result["missing"]) >= {"date", "time", "hours"}
    alternatives = req("Need a limo tomorrow or Friday at 7 PM for 6 hours, group of 8, pickup at Taj or Marina",
                       region="in_chennai")
    clarified = decide(alternatives)
    assert clarified["action"] == "ask_customer" and set(clarified["missing"]) >= {"date", "pickup"}


def test_relative_tomorrow_date_is_understood():
    from datetime import date
    from app.extract import parse_date
    assert parse_date("tomorrow", date(2026, 12, 21))[0] == date(2026, 12, 22)
    assert parse_date("day after tomorrow", date(2026, 12, 21))[0] == date(2026, 12, 23)


def test_second_distinct_payment_link_flags_booking_for_review_once(api, monkeypatch):
    import hashlib
    import hmac
    import json
    c, _ = api
    from app import main
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", "webhook-secret")
    owner_alerts = []
    monkeypatch.setattr(main.notify, "send_owner_copy", lambda *args: owner_alerts.append(args) or {"status": "sent"})
    booking = c.post("/api/decide", json=book_payload()).json()
    owner_alerts.clear()  # ignore the initial new-booking owner notification
    bid = booking["booking_id"]

    def send(reference, link_id, amount):
        event = {"event": "payment_link.paid", "payload": {"payment_link": {"entity": {
            "reference_id": reference, "id": link_id, "amount_paid": int(amount * 100), "status": "paid"}}}}
        raw = json.dumps(event).encode()
        sig = hmac.new(b"webhook-secret", raw, hashlib.sha256).hexdigest()
        return c.post("/api/razorpay-webhook", content=raw, headers={"X-Razorpay-Signature": sig})

    assert send(f"{bid}-A", "plink_adv", booking["deposit"]).json()["confirmed"] is True
    review = send(f"{bid}-F", "plink_full", booking["total"])
    assert review.status_code == 200 and review.json()["already_confirmed"] is True
    row = c.get("/api/bookings", headers={"X-Admin-Key": "secret-key"}).json()[0]
    assert row["status"] == "payment_review" and row["extra_payment_link_id"] == "plink_full"
    from app import bookings
    assert row["vehicle_id"] in bookings.live_busy("in_chennai")  # original confirmed booking remains reserved
    duplicate = c.post("/api/decide", json=book_payload()).json()
    assert duplicate["booking_id"] == bid and duplicate["booking_status"] == "payment_review"
    send(f"{bid}-F", "plink_full", booking["total"])
    assert len(owner_alerts) == 1
    resolved = c.post(f"/api/bookings/{bid}/resolve-payment-review", headers={"X-Admin-Key": "secret-key"})
    assert resolved.status_code == 200 and resolved.json()["status"] == "confirmed"


def test_expired_booking_hold_cannot_be_manually_confirmed(api, monkeypatch):
    import os
    import sqlite3
    from datetime import datetime, timedelta
    c, _ = api
    booking = c.post("/api/decide", json=book_payload()).json()
    monkeypatch.setenv("BOOKING_HOLD_HOURS", "1")
    db = sqlite3.connect(os.environ["BOOKINGS_DB"])
    db.execute("UPDATE bookings SET created_at=? WHERE booking_id=?",
               ((datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds"), booking["booking_id"]))
    db.commit()
    db.close()
    result = c.post(f"/api/bookings/{booking['booking_id']}/mark-paid", headers={"X-Admin-Key": "secret-key"})
    assert result.status_code == 409
    row = c.get("/api/bookings", headers={"X-Admin-Key": "secret-key"}).json()[0]
    assert row["status"] == "expired"


def test_legacy_database_migration_backfills_duplicate_fingerprints(tmp_path, monkeypatch):
    import sqlite3
    from datetime import datetime
    from app import bookings
    path = tmp_path / "legacy.db"
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE bookings(
        booking_id TEXT PRIMARY KEY, region TEXT, status TEXT, created_at TEXT, vehicle_id TEXT, vehicle_class TEXT,
        start_at TEXT, end_at TEXT, customer_name TEXT, email TEXT, phone TEXT, pickup TEXT, drop_loc TEXT,
        passengers INTEGER, total REAL, deposit REAL, pay_link TEXT, trip_date TEXT, trip_time TEXT)""")
    values = ("IN-OLD001", "in_chennai", "awaiting_payment", datetime.now().isoformat(timespec="seconds"),
              "V-IN-05", "suv_7_ac", "2027-06-15T20:00", "2027-06-16T00:00", "Customer", "c@example.com",
              "98765 43210", "Vadapalani, Chennai", "Bus Terminus", 7, 2200, 1000, "", "2027-06-15", "20:00")
    db.execute("INSERT INTO bookings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
    duplicate = list(values); duplicate[0] = "IN-OLD002"; duplicate[3] = datetime.now().isoformat(timespec="seconds")
    db.execute("INSERT INTO bookings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", duplicate)
    db.commit(); db.close()
    monkeypatch.setenv("BOOKINGS_DB", str(path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    dec = {"date": "2027-06-15", "window_start": "2027-06-15T20:00", "window_end": "2027-06-16T00:00",
           "pickup": "Vadapalani, Chennai", "drop": "Bus Terminus", "passengers": 7, "vehicle_id": "V-IN-06",
           "vehicle_class": "suv_7_ac", "total": 2200, "deposit": 1000, "pickup_time": "20:00"}
    req = {"from_email": "c@example.com", "from_phone": "98765 43210", "form": {}}
    bid, is_new = bookings.create("in_chennai", dec, req)
    assert bid in {"IN-OLD001", "IN-OLD002"} and is_new is False
    rows = bookings.list_all()
    assert len(rows) == 2 and all(row["request_fingerprint"] for row in rows)


def test_owner_can_cancel_unpaid_hold_and_release_vehicle(api):
    c, _ = api

    booking = c.post("/api/decide", json=book_payload()).json()
    bid = booking["booking_id"]

    headers = {"X-Admin-Key": "secret-key"}

    cancelled = c.post(
        f"/api/bookings/{bid}/cancel",
        headers=headers
    )

    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    from app import bookings

    assert bookings.get(bid)["status"] == "cancelled"

    assert bookings.get(bid)["vehicle_id"] not in bookings.live_busy("in_chennai")

    again = c.post(
        f"/api/bookings/{bid}/cancel",
        headers=headers
    )

    assert again.status_code == 200
    assert again.json()["already_cancelled"] is True


def test_late_razorpay_payment_after_expiry_is_flagged_for_review(api, monkeypatch):
    import os
    import sqlite3
    from datetime import datetime, timedelta
    from app import bookings
    c, _ = api
    booking = c.post("/api/decide", json=book_payload()).json()
    monkeypatch.setenv("BOOKING_HOLD_HOURS", "1")
    db = sqlite3.connect(os.environ["BOOKINGS_DB"])
    db.execute("UPDATE bookings SET created_at=? WHERE booking_id=?",
               ((datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds"), booking["booking_id"]))
    db.commit(); db.close()
    row, _, newly = bookings.mark_paid(booking["booking_id"], "advance", booking["deposit"], expected_link_id="plink_adv")
    assert newly is False and row["status"] == "payment_review"
    assert row["payment_review_from_status"] == "expired"
    resolved = bookings.resolve_payment_review(booking["booking_id"])
    assert resolved["status"] == "expired"
