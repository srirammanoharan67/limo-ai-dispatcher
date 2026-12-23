
"""FastAPI service: booking decisions, manual reviews, payments and notifications."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from . import bookings, envfile, notify, payments
from .data import load_store
from .engine import decide, redraft
from .llm import get_llm
from .regions import DEFAULT_REGION, display_cities, load_region, locate, region_keys
from .replies import confirmation_reply, money
from .share import contact_links, digits_for


log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(_payment_watcher())
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


app = FastAPI(title="Limo Dispatcher", version="2.1", lifespan=lifespan)

STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")

llm = get_llm()
_hits = defaultdict(deque)
_send_hits = defaultdict(deque)


class Message(BaseModel):
    region: str = DEFAULT_REGION
    from_name: str = Field("", max_length=80)
    from_email: str = Field("", max_length=120)
    from_phone: str = Field("", max_length=30)
    subject: str = Field("", max_length=200)
    body: str = Field("", max_length=4000)
    received_at: str | None = Field(None, description="ISO time; defaults to now")
    request_id: str = Field(
        default_factory=lambda: secrets.token_urlsafe(10),
        max_length=80,
    )
    channel: str = "email"
    form: dict | None = None
    auto_send: bool = False


def _booking_contact_missing(req, cfg, dec, review=None):
    """Validate customer details and required trip locations before booking."""
    form = req.get("form") or {}
    review = review or {}

    def clean(value):
        return str(value or "").strip()

    name = clean(
        req.get("from_name")
        or form.get("name")
        or review.get("customer_name")
        or review.get("name")
    )

    email = clean(
        req.get("from_email")
        or form.get("email")
        or review.get("email")
    )

    phone = clean(
        req.get("from_phone")
        or form.get("phone")
        or review.get("phone")
    )

    digits = digits_for(phone, cfg["country_code"])

    missing = []

    if not name:
        missing.append("name")

    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        missing.append("valid email")

    if not (digits and digits.isdigit() and 11 <= len(digits) <= 15):
        missing.append("valid phone number")

    if not clean(dec.get("pickup")):
        missing.append("pickup location")

    if not clean(dec.get("drop")):
        missing.append("drop location")

    return name, email, digits, missing


def _limit(request: Request, per_minute=30):
    ip = request.client.host if request.client else "?"
    q, now = _hits[ip], time.time()

    while q and now - q[0] > 60:
        q.popleft()

    if len(q) >= per_minute:
        raise HTTPException(429, "Too many requests, please slow down.")

    q.append(now)


def _send_limit(request: Request, recipients):
    """Limit automatic messages per IP and recipient."""
    now = time.time()
    ip = request.client.host if request.client else "?"

    keys = [(("ip", ip), 5, 3600)]
    keys += [(("to", r), 3, 86400) for r in recipients if r]

    for key, cap, window in keys:
        q = _send_hits[key]

        while q and now - q[0] > window:
            q.popleft()

        if len(q) >= cap:
            raise HTTPException(
                429,
                "Too many automatic messages sent recently. Please try again later.",
            )

    for key, _, _ in keys:
        _send_hits[key].append(now)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


def _is_local(request: Request) -> bool:
    host = request.client.host if request.client else ""
    return (
        host in ("127.0.0.1", "::1", "localhost", "testclient")
        and not request.headers.get("x-forwarded-for")
    )


def _local_only(request: Request):
    if not _is_local(request):
        raise HTTPException(
            403,
            "The Setup page only works on the computer that is running the app.",
        )


@app.get("/api/health/live")
def health_live():
    return {"ok": True}


@app.get("/api/health")
def health(request: Request):
    database = (
        "postgresql"
        if (os.getenv("DATABASE_URL") or "").startswith(
            ("postgres://", "postgresql://")
        )
        else "sqlite"
    )

    try:
        bookings.ping()
    except Exception as exc:
        log.error("database health check failed: %s", str(exc)[:180])
        raise HTTPException(
            503,
            "Booking database is unavailable. Check DATABASE_URL and database access.",
        )

    try:
        channels = notify.channels_status()
    except Exception:
        log.exception("Could not read notification channel status")
        channels = {}

    return {
        "ok": True,
        "llm_assist": bool(llm),
        "regions": region_keys(),
        "channels": channels,
        "database": database,
        "database_ready": True,
        "setup_available": _is_local(request),
    }


@app.get("/api/regions")
def regions():
    out = []

    for key in region_keys():
        cfg = load_region(key)

        out.append({
            "key": key,
            "name": cfg["name"],
            "currency": cfg["currency"],
            "symbol": cfg["symbol"],
            "cities": display_cities(cfg),
            "default_city": cfg["areas"][0]["name"],
            "ask_under21": cfg["ask_under21"],
            "outstation": cfg.get("outstation") == "escalate",
            "airport": cfg["airport"]["label"],
            "country_code": cfg["country_code"],
            "trip_types": cfg["trip_types"],
            "ac_choice": bool(cfg.get("ac_choice")),
            "business": cfg["business"]["name"],
        })

    return out


@app.get("/api/locate")
def api_locate(
    request: Request,
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
):
    _limit(request)
    return locate(lat, lon)


def _safe_owner_copy(subject: str, body: str, business_name: str):
    """Owner notification failure must not undo a saved booking."""
    try:
        return notify.send_owner_copy(subject, body, business_name)
    except Exception:
        log.exception("Owner notification failed: %s", subject)
        return {"status": "failed"}


def _safe_customer_email(to: str, subject: str, body: str, business_name: str):
    """Customer email failure must not undo a saved booking."""
    try:
        return notify.send_email(to, subject, body, business_name)
    except Exception:
        log.exception("Customer email failed: %s", subject)
        return {
            "status": "failed",
            "detail": "Email delivery could not be completed.",
        }


def _tell_owner_manual_review(review_id: str, req: dict, dec: dict, cfg: dict):
    """Notify the owner that a short-notice request needs approval."""
    try:
        form = req.get("form") or {}

        body = "\n".join([
            f"New manual booking review: {review_id}",
            "",
            "This request has NOT been confirmed.",
            "No vehicle has been reserved and no payment link has been created.",
            "",
            f"Customer: {req.get('from_name') or '-'}",
            f"Email: {req.get('from_email') or form.get('email') or '-'}",
            f"Phone: {req.get('from_phone') or form.get('phone') or '-'}",
            "",
            f"Trip date: {dec.get('date') or '-'}",
            f"Pickup time: {dec.get('pickup_time') or '-'}",
            f"Passengers: {dec.get('passengers') or '-'}",
            f"Pickup: {dec.get('pickup') or '-'}",
            f"Drop: {dec.get('drop') or '-'}",
            "",
            "Open the owner dashboard to review this request.",
        ])

        _safe_owner_copy(
            f"Manual review required: {review_id}",
            body,
            cfg["business"]["name"],
        )

    except Exception:
        log.exception("Could not prepare manual-review owner notification")


def _manual_review_reply(review_id: str, req: dict, cfg: dict) -> str:
    first = (req.get("from_name") or "there").strip().split()[0]

    return (
        f"Hi {first},\n\n"
        "Thank you for contacting us. Your trip request has been received "
        "and sent to our team for manual review because it is at short notice.\n\n"
        f"Reference: {review_id}\n\n"
        "Your booking is NOT confirmed yet. No vehicle has been reserved "
        "and no payment is required at this stage. Our team will check "
        "availability and contact you.\n\n"
        f"{cfg['business']['name']}"
    )


@app.post("/api/decide")
def api_decide(msg: Message, request: Request):
    _limit(request)

    if not msg.body.strip() and not msg.form:
        raise HTTPException(422, "Send a message or the booking form fields.")

    try:
        store = load_store(msg.region)
    except KeyError:
        raise HTTPException(422, f"Unknown region '{msg.region}'.")

    cfg = store.cfg
    req = msg.model_dump()
    req["received_at"] = (
        msg.received_at or datetime.now().isoformat(timespec="minutes")
    )[:16]

    try:
        datetime.fromisoformat(req["received_at"])
    except ValueError:
        raise HTTPException(
            422,
            "received_at must look like 2026-11-20T09:44",
        )

    dec = decide(req, store, llm, use_live=True)

    form = req.get("form") or {}
    email = (req.get("from_email") or form.get("email") or "").strip()
    digits = digits_for(
        req.get("from_phone") or form.get("phone") or "",
        cfg["country_code"],
    )

    # Short-notice requests go to the manual-review queue.
    # They do not reserve a vehicle or create payment links.
    if (
        msg.auto_send
        and dec.get("action") == "escalate"
        and dec.get("reason") == "short_notice"
    ):
        review_id, is_new_review = bookings.create_manual_review(
            cfg["key"],
            req,
            dec,
            "short_notice",
        )

        existing_review = bookings.get_manual_review(review_id)
        actual_status = (
            existing_review.get("status")
            if existing_review
            else "pending"
        )

        dec["manual_review_id"] = review_id
        dec["manual_review_status"] = actual_status
        dec["draft_reply"] = _manual_review_reply(review_id, req, cfg)

        if email and is_new_review:
            subject = f"Trip request received - {review_id}"
            delivery = _safe_customer_email(
                email,
                subject,
                dec["draft_reply"],
                cfg["business"]["name"],
            )
            dec["delivery"] = {
                "email": delivery,
                "whatsapp": {
                    "status": "skipped",
                    "detail": "WhatsApp is not sent automatically.",
                },
            }
        elif email:
            dec["delivery"] = {
                "email": {
                    "status": "skipped",
                    "detail": "This request is already in the manual-review queue.",
                },
                "whatsapp": {
                    "status": "skipped",
                    "detail": "No duplicate message was sent.",
                },
            }

        if is_new_review:
            _tell_owner_manual_review(review_id, req, dec, cfg)

        dec["links"] = contact_links(req, dec, cfg)

        return JSONResponse(
            json.loads(json.dumps(_public(dec), default=str))
        )

    booking_missing = []

    if msg.auto_send and dec["action"] == "quote":
        customer_name, email, digits, booking_missing = (
            _booking_contact_missing(req, cfg, dec)
        )

        if not email:
            dec["needs_email"] = True

        if booking_missing:
            dec["needs_booking_details"] = booking_missing
        else:
            req["from_name"] = customer_name
            req["from_email"] = email
            req["from_phone"] = digits

    is_new = False
    existing = {}

    if (
        msg.auto_send
        and dec["action"] == "quote"
        and email
        and not booking_missing
    ):
        _send_limit(request, [email.lower(), digits])

        hold = bookings.hold_hours(
            cfg["limits"].get("hold_hours", 24)
        )

        bid, is_new = bookings.create(
            cfg["key"],
            dec,
            req,
            hold,
        )

        if bid is None:
            raise HTTPException(
                409,
                "Sorry, that vehicle was just booked by someone else. "
                "Please press Get quote again.",
            )

        dec["booking_id"] = bid

        if is_new:
            links = payments.create_payment_links(
                cfg,
                bid,
                dec["deposit"],
                dec["total"],
                req.get("from_name", ""),
                email,
                digits,
                hold,
            )

            if links:
                dec["pay_link"] = links["adv"]["url"]
                dec["pay_link_full"] = (
                    links["full"]["url"] if links["full"] else None
                )
                bookings.set_links(bid, links["adv"], links["full"])

        else:
            # Reuse the original saved quote on repeat submissions.
            existing = bookings.get(bid) or {}

            dec.update({
                "vehicle_id": existing.get("vehicle_id"),
                "vehicle_class": existing.get("vehicle_class"),
                "vehicle_label": cfg["labels"].get(
                    existing.get("vehicle_class"),
                    existing.get("vehicle_class"),
                ),
                "date": existing.get("trip_date"),
                "pickup_time": existing.get("trip_time"),
                "passengers": existing.get("passengers"),
                "pickup": existing.get("pickup"),
                "drop": existing.get("drop_loc"),
                "total": existing.get("total"),
                "deposit": existing.get("deposit"),
                "window_start": existing.get("start_at"),
                "window_end": existing.get("end_at"),
                "booking_status": existing.get("status"),
            })

            pct = float(cfg["surcharge"]["pct"])
            charge = round(
                float(existing.get("total") or 0) / (1 + pct / 100),
                2,
            )
            gratuity = round(
                float(existing.get("total") or 0) - charge,
                2,
            )

            duration = (
                datetime.fromisoformat(existing["end_at"])
                - datetime.fromisoformat(existing["start_at"])
            ).total_seconds() / 3600

            dec["vehicle_charge"] = charge
            dec["gratuity"] = gratuity
            dec["billed_hours"] = (
                0
                if duration <= 1.5 and dec.get("service_type") == "airport"
                else duration
            )

            dec["breakdown"] = [
                {
                    "label": "Vehicle charge",
                    "display": money(charge, cfg),
                },
                {
                    "label": f"{cfg['surcharge']['label']} ({pct:g}%)",
                    "display": money(gratuity, cfg),
                },
                {
                    "label": "Total",
                    "display": money(existing["total"], cfg),
                    "bold": True,
                },
                {
                    "label": cfg["deposit"]["label"],
                    "display": money(existing["deposit"], cfg),
                },
            ]

            if existing.get("status") in (
                "confirmed",
                "payment_review",
                "expired",
                "cancelled",
            ):
                dec["pay_link"] = None
                dec["pay_link_full"] = None
            else:
                dec["pay_link"] = existing.get("pay_link") or None
                dec["pay_link_full"] = existing.get("pay_link_full") or None

        if not is_new and existing.get("status") == "confirmed":
            dec["draft_reply"] = confirmation_reply(
                existing,
                cfg,
                existing.get("paid_kind") or "advance",
                existing.get("paid_amount"),
            )

        elif not is_new and existing.get("status") == "payment_review":
            first = (req.get("from_name") or "there").split()[0]
            dec["draft_reply"] = (
                f"Hi {first},\n\n"
                f"We have received a payment notification for booking {bid}, "
                "but our team needs to verify it. Please do not make another "
                "payment. We will contact you shortly.\n\n"
                + cfg["business"]["name"]
            )

        else:
            dec["draft_reply"] = redraft(req, dec, store)

        subject = f"Your {cfg['business']['name']} quote {bid}"

        if is_new:
            bookings.set_email_content(
                bid,
                subject,
                dec["draft_reply"],
            )

            try:
                dec["delivery"] = notify.deliver(
                    dec["draft_reply"],
                    subject,
                    email,
                    digits,
                    cfg["business"]["name"],
                )
            except Exception:
                log.exception("Booking notification failed for %s", bid)
                dec["delivery"] = {
                    "email": {"status": "failed"},
                    "whatsapp": {"status": "failed"},
                }

            bookings.set_email_status(
                bid,
                (dec["delivery"].get("email") or {}).get("status", "failed"),
            )

        else:
            dec["delivery"] = {
                "email": {
                    "status": "skipped",
                    "detail": "This booking already exists; no duplicate email was sent.",
                },
                "whatsapp": {
                    "status": "skipped",
                    "detail": "This booking already exists; no duplicate message was sent.",
                },
            }

    dec["links"] = contact_links(req, dec, cfg)

    return JSONResponse(
        json.loads(json.dumps(_public(dec), default=str))
    )


def _public(dec: dict) -> dict:
    """Remove internal information and provider error details."""
    dec.pop("internal_note", None)
    dec.pop("customer_flags", None)

    if dec.get("reason") == "blocked_customer":
        dec["reason"] = "needs_review"

    for channel, result in (dec.get("delivery") or {}).items():
        if not isinstance(result, dict):
            continue

        if result.get("status") == "failed":
            log.warning(
                "Could not send %s for %s",
                channel,
                dec.get("booking_id") or dec.get("manual_review_id"),
            )
            result["detail"] = "Please use the contact button below."

    return dec


# ----------------------------------------------------------------
# Owner tools

def _admin(key):
    expected = os.getenv("ADMIN_KEY", "")

    if not expected:
        raise HTTPException(
            403,
            "Owner tools are switched off. Set ADMIN_KEY in your .env file to use them.",
        )

    if not key or not secrets.compare_digest(key, expected):
        raise HTTPException(401, "Wrong admin key.")


@app.get("/owner")
def owner_page():
    return FileResponse(STATIC / "owner.html")


@app.get("/api/bookings")
def list_bookings(
    request: Request,
    x_admin_key: str | None = Header(None),
):
    _limit(request, 40)
    _admin(x_admin_key)
    return bookings.list_all()


@app.get("/api/manual-reviews")
def list_manual_reviews(
    request: Request,
    region: str | None = None,
    x_admin_key: str | None = Header(None),
):
    """List requests awaiting owner review and recently resolved reviews."""
    _limit(request, 40)
    _admin(x_admin_key)

    if region:
        try:
            load_store(region)
        except KeyError:
            raise HTTPException(422, "Unknown region.")

    return bookings.list_manual_reviews(region=region)


@app.post("/api/manual-reviews/{review_id}/approve")
def approve_manual_review(
    request: Request,
    review_id: str,
    x_admin_key: str | None = Header(None),
):
    """Recheck availability and price, then create a booking after owner approval."""
    _limit(request, 20)
    _admin(x_admin_key)

    if not bookings.claim_manual_review(review_id):
        review = bookings.get_manual_review(review_id)

        if not review:
            raise HTTPException(404, "Manual review not found.")

        raise HTTPException(
            409,
            f"This request is not pending approval. Current status: {review.get('status')}.",
        )

    booking_created = False

    try:
        review = bookings.get_manual_review(review_id)

        if not review:
            raise HTTPException(404, "Manual review not found.")

        if review.get("reason") != "short_notice":
            raise HTTPException(
                409,
                "This approval route is only for short-notice requests.",
            )

        req = review["request"]

        try:
            store = load_store(review["region"])
        except KeyError:
            raise HTTPException(422, "The request's region is no longer available.")

        cfg = store.cfg
        req["received_at"] = datetime.now().isoformat(timespec="minutes")

        dec = decide(
            req,
            store,
            llm,
            use_live=True,
            allow_short_notice=True,
        )

        if dec.get("action") != "quote":
            bookings.release_manual_review(review_id)
            raise HTTPException(
                409,
                "This request cannot be approved with the current availability "
                f"or booking rules. Reason: {dec.get('reason', 'review_required')}. "
                "The request has been returned to the pending queue.",
            )

        customer_name, email, digits, booking_missing = (
            _booking_contact_missing(req, cfg, dec, review)
        )

        if booking_missing:
            raise HTTPException(
                409,
                "Cannot approve this request. Missing or invalid details: "
                + ", ".join(booking_missing)
                + ". Update the request before approving it. "
                "The request has been returned to the pending queue.",
            )

        req["from_name"] = customer_name
        req["from_email"] = email
        req["from_phone"] = digits

        hold = bookings.hold_hours(
            cfg["limits"].get("hold_hours", 24)
        )

        bid, is_new = bookings.create(
            cfg["key"],
            dec,
            req,
            hold,
        )

        if bid is None:
            bookings.release_manual_review(review_id)
            raise HTTPException(
                409,
                "The vehicle is no longer available. The request has been "
                "returned to the pending queue.",
            )

        booking_created = True
        dec["booking_id"] = bid

        resolved = bookings.resolve_manual_review(
            review_id,
            "approved",
            expected_status="processing",
        )

        if not resolved:
            log.error(
                "Booking %s created, but manual review %s could not be resolved.",
                bid,
                review_id,
            )
            raise HTTPException(
                500,
                "The booking was created, but the review status could not be updated. "
                "Please check the owner dashboard before retrying.",
            )

        if not is_new:
            return {
                "review_id": review_id,
                "review_status": "approved",
                "booking_id": bid,
                "booking_status": (bookings.get(bid) or {}).get("status"),
                "already_exists": True,
                "message": "An existing booking matched this request. No duplicate booking or email was created.",
            }

        links = payments.create_payment_links(
            cfg,
            bid,
            dec["deposit"],
            dec["total"],
            req.get("from_name", ""),
            email,
            digits,
            hold,
        )

        if links:
            dec["pay_link"] = links["adv"]["url"]
            dec["pay_link_full"] = (
                links["full"]["url"] if links["full"] else None
            )
            bookings.set_links(bid, links["adv"], links["full"])

        dec["draft_reply"] = redraft(req, dec, store)
        subject = f"Your {cfg['business']['name']} quote {bid}"

        bookings.set_email_content(
            bid,
            subject,
            dec["draft_reply"],
        )

        try:
            delivery = notify.deliver(
                dec["draft_reply"],
                subject,
                email,
                digits,
                cfg["business"]["name"],
            )
        except Exception:
            log.exception(
                "Approved booking notification failed for %s",
                bid,
            )
            delivery = {
                "email": {"status": "failed"},
                "whatsapp": {"status": "failed"},
            }

        bookings.set_email_status(
            bid,
            (delivery.get("email") or {}).get("status", "failed"),
        )

        dec["delivery"] = delivery
        dec["links"] = contact_links(req, dec, cfg)

        return {
            "review_id": review_id,
            "review_status": "approved",
            "booking_id": bid,
            "booking_status": (bookings.get(bid) or {}).get("status"),
            "already_exists": False,
            "delivery": delivery,
        }

    except HTTPException:
        if not booking_created:
            try:
                bookings.release_manual_review(review_id)
            except Exception:
                log.exception("Could not release manual review %s", review_id)
        raise

    except Exception:
        log.exception("Manual-review approval failed for %s", review_id)

        if not booking_created:
            try:
                bookings.release_manual_review(review_id)
            except Exception:
                log.exception("Could not release manual review %s", review_id)

        raise HTTPException(
            500,
            "Approval could not be completed. Check the owner dashboard and server log.",
        )


@app.post("/api/manual-reviews/{review_id}/reject")
def reject_manual_review(
    request: Request,
    review_id: str,
    x_admin_key: str | None = Header(None),
):
    """Reject a pending manual review and notify the customer by email."""
    _limit(request, 20)
    _admin(x_admin_key)

    if not bookings.claim_manual_review(review_id):
        existing = bookings.get_manual_review(review_id)

        if not existing:
            raise HTTPException(404, "Manual review not found.")

        raise HTTPException(
            409,
            f"This request is not pending. Current status: {existing.get('status')}.",
        )

    review = bookings.get_manual_review(review_id)

    if not review:
        bookings.release_manual_review(review_id)
        raise HTTPException(404, "Manual review not found.")

    resolved = bookings.resolve_manual_review(
        review_id,
        "rejected",
        expected_status="processing",
    )

    if not resolved:
        existing = bookings.get_manual_review(review_id)

        if not existing:
            raise HTTPException(404, "Manual review not found.")

        raise HTTPException(
            409,
            f"The request could not be rejected. Current status: {existing.get('status')}.",
        )

    req = review.get("request") or {}
    form = req.get("form") or {}

    customer_email = (
        review.get("email")
        or req.get("from_email")
        or form.get("email")
        or ""
    ).strip()

    customer_name = (
        review.get("customer_name")
        or req.get("from_name")
        or "there"
    ).strip()

    first_name = customer_name.split()[0] if customer_name else "there"

    try:
        cfg = load_region(review["region"])
        business_name = cfg["business"]["name"]
    except Exception:
        log.exception(
            "Could not load business settings for rejected review %s",
            review_id,
        )
        business_name = "Our team"

    if customer_email:
        subject = f"Update on your trip request - {review_id}"

        body = (
            f"Hi {first_name},\n\n"
            "Thank you for contacting us and sharing your trip details.\n\n"
            "Our team has reviewed your request. Unfortunately, "
            "we are unable to accept this trip request at this time.\n\n"
            f"Reference: {review_id}\n\n"
            "Please note:\n"
            "- Your request has not become a booking.\n"
            "- No vehicle has been reserved.\n"
            "- No payment is due for this request.\n\n"
            "If you would like help with another date or travel arrangement, "
            "please contact us. We will be happy to assist you with available alternatives.\n\n"
            f"Regards,\n{business_name}"
        )

        delivery = _safe_customer_email(
            customer_email,
            subject,
            body,
            business_name,
        )

        email_status = delivery.get("status", "failed")
        email_detail = delivery.get("detail", "")

        if email_status not in ("sent", "failed"):
            email_status = "failed"

    else:
        delivery = {
            "status": "skipped",
            "detail": "No customer email address was available for this request.",
        }
        email_status = "skipped"
        email_detail = delivery["detail"]

    try:
        bookings.set_manual_review_email_status(
            review_id,
            email_status,
            email_detail,
        )
    except Exception:
        log.exception(
            "Could not save rejection email status for review %s",
            review_id,
        )

    if email_status == "sent":
        message = "The request was rejected and the customer rejection email was sent."
    elif email_status == "skipped":
        message = "The request was rejected, but no customer email address was available."
    else:
        message = (
            "The request was rejected, but the customer email could not be sent. "
            "You can check the email configuration and contact the customer manually."
        )

    return {
        "review_id": review_id,
        "status": "rejected",
        "email": {
            "status": email_status,
            "detail": email_detail,
        },
        "message": message,
    }


def check_payments() -> int:
    """Check advance, legacy full, and balance payment links."""
    done = 0

    for booking in bookings.awaiting_with_links():
        if (
            booking.get("status") == "confirmed"
            and booking.get("payment_status") == "balance_pending"
        ):
            links = (
                ("balance", booking.get("link_id_balance")),
            )
        else:
            links = (
                ("advance", booking.get("link_id_adv")),
                ("full", booking.get("link_id_full")),
            )

        for kind, link_id in links:
            if not link_id:
                continue

            status = payments.fetch_link(link_id)

            if status and status.get("status") == "paid":
                result = _confirm_paid(
                    booking["booking_id"],
                    kind,
                    status["amount_paid"],
                    expected_link_id=link_id,
                )

                if result and result["confirmed"]:
                    done += 1

                break

    return done


async def _payment_watcher():
    """Check payment links periodically while the app is running."""
    try:
        every = max(15, int(os.getenv("PAYMENT_POLL_SECONDS", "60")))
    except ValueError:
        every = 60

    while True:
        await asyncio.sleep(every)

        try:
            if payments.configured():
                await run_in_threadpool(check_payments)
        except Exception:
            log.exception("Automatic payment check failed")


@app.post("/api/payments/check")
def payments_check(
    request: Request,
    x_admin_key: str | None = Header(None),
):
    _limit(request, 20)
    _admin(x_admin_key)

    confirmed = check_payments()
    reviews = sum(
        1
        for booking in bookings.list_all()
        if booking.get("status") == "payment_review"
    )

    return {
        "confirmed": confirmed,
        "needs_review": reviews,
    }


def _confirm_paid(
    booking_id: str,
    kind: str,
    amount,
    expected_link_id: str | None = None,
):
    """Confirm a payment once and send one combined customer notification."""
    booking, sibling, newly_confirmed = bookings.mark_paid(
        booking_id,
        kind,
        amount,
        expected_link_id=expected_link_id,
    )

    if not booking:
        return None

    if not newly_confirmed:
        if (
            booking.get("status") == "payment_review"
            and booking.get("extra_payment_link_id") == expected_link_id
            and bookings.claim_payment_review_alert(booking_id)
        ):
            try:
                cfg = load_store(booking["region"]).cfg

                _safe_owner_copy(
                    f"Payment review required for booking {booking_id}",
                    (
                        f"A payment for booking {booking_id} needs manual review.\n"
                        f"Booking status before review: {booking.get('payment_review_from_status')}\n"
                        f"Recorded payment type/amount: {booking.get('paid_kind')} / {booking.get('paid_amount')}\n"
                        f"Additional or late payment amount: {booking.get('extra_paid_amount')}\n"
                        f"Razorpay link: {booking.get('extra_payment_link_id')}\n"
                        "Please check the Razorpay dashboard, verify the booking/vehicle "
                        "status, and resolve or refund the payment before clearing this review."
                    ),
                    cfg["business"]["name"],
                )
            except Exception:
                log.exception(
                    "Could not notify owner about payment review for %s",
                    booking_id,
                )

        return {
            "confirmed": False,
            "booking": booking,
            "delivery": None,
        }

    # Cancel only an obsolete sibling payment link.
    if kind in ("advance", "full") and sibling:
        try:
            payments.cancel_link(sibling)
        except Exception:
            log.exception(
                "Could not cancel sibling payment link for %s",
                booking_id,
            )

    cfg = load_store(booking["region"]).cfg
    paid_amount = booking["paid_amount"]
    balance_link_url = None

    # Create the balance link after receiving an advance.
    # Do not send a separate balance email.
    if (
        kind == "advance"
        and booking.get("payment_status") == "balance_pending"
        and float(booking.get("balance_due") or 0) > 0
    ):
        if bookings.claim_balance_link(booking_id):
            try:
                balance = float(booking.get("balance_due") or 0)

                balance_link = payments.create_balance_payment_link(
                    cfg,
                    booking_id,
                    balance,
                    booking.get("customer_name") or "",
                    booking.get("email") or "",
                    digits_for(
                        booking.get("phone"),
                        cfg["country_code"],
                    ),
                )

                if not balance_link:
                    bookings.release_balance_link_claim(booking_id)
                    log.error(
                        "Could not create balance payment link for %s",
                        booking_id,
                    )

                elif bookings.set_balance_link(booking_id, balance_link):
                    balance_link_url = balance_link["url"]

                else:
                    # The provider link exists, but saving it failed.
                    # Keep the claim locked to prevent duplicate links.
                    log.error(
                        "Balance link was created but could not be saved for %s",
                        booking_id,
                    )

            except Exception:
                bookings.release_balance_link_claim(booking_id)
                log.exception(
                    "Balance link creation failed for %s",
                    booking_id,
                )

    # Refresh the booking so an existing balance link can also be included.
    latest_booking = bookings.get(booking_id) or booking
    booking = latest_booking

    if (
        kind == "advance"
        and booking.get("payment_status") == "balance_pending"
        and not balance_link_url
    ):
        balance_link_url = booking.get("pay_link_balance") or None

    # A balance payment completes the original booking payment.
    confirmation_kind = "full" if kind == "balance" else kind

    message = confirmation_reply(
        booking,
        cfg,
        confirmation_kind,
        paid_amount,
        balance_link=balance_link_url,
    )

    subject = (
        f"Payment received - booking {booking_id}"
        if kind == "advance"
        else f"Booking {booking_id} confirmed"
    )

    bookings.set_email_content(
        booking_id,
        subject,
        message,
    )

    # Save the same combined message for the balance resend action.
    if (
        kind == "advance"
        and booking.get("payment_status") == "balance_pending"
        and balance_link_url
    ):
        bookings.set_balance_email_content(
            booking_id,
            subject,
            message,
        )

    try:
        delivery = notify.deliver(
            message,
            subject,
            booking.get("email") or "",
            digits_for(
                booking.get("phone"),
                cfg["country_code"],
            ),
            cfg["business"]["name"],
        )
    except Exception:
        log.exception(
            "Payment confirmation notification failed for %s",
            booking_id,
        )
        delivery = {
            "email": {"status": "failed"},
            "whatsapp": {"status": "failed"},
        }

    email_status = (
        delivery.get("email") or {}
    ).get("status", "failed")

    bookings.set_email_status(
        booking_id,
        email_status,
    )

    if (
        kind == "advance"
        and booking.get("payment_status") == "balance_pending"
        and balance_link_url
    ):
        bookings.set_balance_email_status(
            booking_id,
            email_status,
        )

    return {
        "confirmed": True,
        "booking": booking,
        "delivery": delivery,
    }


@app.post("/api/bookings/{booking_id}/mark-paid")
def mark_paid(
    request: Request,
    booking_id: str,
    kind: str = Query("advance", pattern="^(advance|full|balance)$"),
    x_admin_key: str | None = Header(None),
):
    """Owner-only option for payments received by UPI or bank transfer."""
    _limit(request, 20)
    _admin(x_admin_key)

    result = _confirm_paid(booking_id, kind, None)

    if result is None:
        raise HTTPException(404, "No such booking.")

    if result["booking"]["status"] == "expired":
        raise HTTPException(
            409,
            "This vehicle hold has expired. Check availability and create a new booking before accepting payment.",
        )

    return {
        "booking_id": booking_id,
        "status": result["booking"]["status"],
        "paid": result["booking"].get("paid_kind"),
        "already_confirmed": not result["confirmed"],
        "delivery": result["delivery"],
    }


@app.post("/api/bookings/{booking_id}/resend-email")
def resend_booking_email(
    request: Request,
    booking_id: str,
    kind: str = Query("booking", pattern="^(booking|balance)$"),
    x_admin_key: str | None = Header(None),
):
    """Owner-only retry for booking or balance payment email."""
    _limit(request, 20)
    _admin(x_admin_key)

    booking = bookings.get(booking_id)

    if not booking:
        raise HTTPException(404, "No such booking.")

    customer_email = (booking.get("email") or "").strip()

    if not customer_email:
        raise HTTPException(
            409,
            "This booking has no customer email address.",
        )

    if kind == "balance":
        if (
            booking.get("status") != "confirmed"
            or booking.get("payment_status") != "balance_pending"
        ):
            raise HTTPException(
                409,
                "This booking is not awaiting balance payment.",
            )

        if not booking.get("pay_link_balance"):
            raise HTTPException(
                409,
                "No balance payment link is available.",
            )

        subject = (
            booking.get("balance_email_subject") or ""
        ).strip()
        body = booking.get("balance_email_body") or ""

        if not subject or not body:
            raise HTTPException(
                409,
                "No saved balance email is available to resend.",
            )

        try:
            cfg = load_store(booking["region"]).cfg

            email_result = notify.send_email(
                customer_email,
                subject,
                body,
                cfg["business"]["name"],
            )

        except Exception:
            log.exception(
                "Balance email retry failed for %s",
                booking_id,
            )
            email_result = {"status": "failed"}

        bookings.set_balance_email_status(
            booking_id,
            email_result.get("status", "failed"),
        )

    else:
        subject = (
            booking.get("email_subject") or ""
        ).strip()
        body = booking.get("email_body") or ""

        if not subject or not body:
            raise HTTPException(
                409,
                "No saved booking email is available to resend.",
            )

        try:
            cfg = load_store(booking["region"]).cfg

            delivery = notify.deliver(
                body,
                subject,
                customer_email,
                digits_for(
                    booking.get("phone"),
                    cfg["country_code"],
                ),
                cfg["business"]["name"],
            )

            email_result = (
                delivery.get("email") or {"status": "failed"}
            )

        except Exception:
            log.exception(
                "Booking email retry failed for %s",
                booking_id,
            )
            email_result = {"status": "failed"}

        bookings.set_email_status(
            booking_id,
            email_result.get("status", "failed"),
        )

    return {
        "booking_id": booking_id,
        "kind": kind,
        "email": email_result,
    }


@app.post("/api/bookings/{booking_id}/resolve-payment-review")
def resolve_booking_payment_review(
    request: Request,
    booking_id: str,
    x_admin_key: str | None = Header(None),
):
    """Owner-only resolution after manually reviewing an additional payment."""
    _limit(request, 20)
    _admin(x_admin_key)

    booking = bookings.get(booking_id)

    if not booking:
        raise HTTPException(404, "No such booking.")

    if booking.get("status") != "payment_review":
        raise HTTPException(409, "This booking does not require payment review.")

    resolved = bookings.resolve_payment_review(booking_id)

    if not resolved:
        raise HTTPException(404, "Booking could not be resolved.")

    return {
        "booking_id": booking_id,
        "status": resolved["status"],
        "message": "Payment review resolved. Previous booking status restored.",
    }


@app.post("/api/bookings/{booking_id}/cancel")
def cancel_booking(
    request: Request,
    booking_id: str,
    x_admin_key: str | None = Header(None),
):
    """Cancel an unpaid hold, record Razorpay outcomes and email the customer."""
    _limit(request, 20)
    _admin(x_admin_key)

    booking = bookings.get(booking_id)

    if not booking:
        raise HTTPException(404, "No such booking.")

    updated = bookings.claim_booking_cancellation(booking_id)

    if not updated:
        latest = bookings.get(booking_id)

        if latest and latest.get("status") == "cancelled":
            return {
                "booking_id": booking_id,
                "status": "cancelled",
                "already_cancelled": True,
                "cancellation_email": {
                    "status": latest.get("cancellation_email_status", "not_attempted"),
                    "detail": latest.get("cancellation_email_detail") or "",
                },
                "advance_link": {
                    "status": latest.get("cancel_link_adv_status", "not_attempted"),
                    "detail": latest.get("cancel_link_adv_detail") or "",
                },
                "full_link": {
                    "status": latest.get("cancel_link_full_status", "not_attempted"),
                    "detail": latest.get("cancel_link_full_detail") or "",
                },
            }

        raise HTTPException(
            409,
            "Only bookings waiting for payment can be cancelled here.",
        )

    advance_result = payments.cancel_link(
        booking.get("link_id_adv")
    ) or {
        "status": "unknown",
        "detail": "No cancellation result was returned.",
    }

    full_result = payments.cancel_link(
        booking.get("link_id_full")
    ) or {
        "status": "unknown",
        "detail": "No cancellation result was returned.",
    }

    bookings.set_payment_link_cancellation_status(
        booking_id,
        "advance",
        advance_result["status"],
        advance_result.get("detail", ""),
    )

    customer_email = (booking.get("email") or "").strip()

    try:
        cfg = load_store(booking["region"]).cfg
        business_name = cfg["business"]["name"]
    except Exception:
        log.exception("Could not load business settings for cancellation %s", booking_id)
        business_name = "Our team"

    if customer_email:
        first_name = (
            (booking.get("customer_name") or "there").strip().split()[0]
        )

        subject = f"Booking {booking_id} cancelled"

        body = "\n".join([
            f"Hi {first_name},",
            "",
            f"Your unpaid booking hold {booking_id} has been cancelled.",
            "",
            f"Trip date: {booking.get('trip_date') or '-'}",
            f"Pickup time: {booking.get('trip_time') or '-'}",
            f"Pickup: {booking.get('pickup') or '-'}",
            f"Drop: {booking.get('drop_loc') or '-'}",
            "",
            "Please do not use any previous payment links for this booking.",
            "If you have already made a payment, please contact us immediately "
            "so our team can verify it.",
            "",
            "No new booking has been created.",
            "",
            f"Regards,\n{business_name}",
        ])

        delivery = _safe_customer_email(
            customer_email,
            subject,
            body,
            business_name,
        )
    else:
        delivery = {
            "status": "skipped",
            "detail": "No customer email address was saved for this booking.",
        }

    email_status = delivery.get("status", "failed")
    if email_status not in ("sent", "failed", "skipped"):
        email_status = "failed"

    email_detail = delivery.get("detail", "")

    bookings.set_cancellation_email_status(
        booking_id,
        email_status,
        email_detail,
    )

    return {
        "booking_id": booking_id,
        "status": "cancelled",
        "already_cancelled": False,
        "cancellation_email": {
            "status": email_status,
            "detail": email_detail,
        },
        "advance_link": advance_result,
        "full_link": full_result,
    }


@app.post("/api/razorpay-webhook")
async def razorpay_webhook(request: Request):
    """Verify Razorpay's signature before processing a payment notification."""
    secret = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")

    if not secret:
        raise HTTPException(
            403,
            "Webhook is switched off. Set RAZORPAY_WEBHOOK_SECRET in your environment.",
        )

    raw = await request.body()

    good = hmac.new(
        secret.encode(),
        raw,
        hashlib.sha256,
    ).hexdigest()

    signature = request.headers.get("X-Razorpay-Signature", "")

    if not hmac.compare_digest(good, signature):
        raise HTTPException(401, "Bad signature.")

    try:
        event = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(400, "Invalid JSON webhook payload.")

    if not isinstance(event, dict):
        raise HTTPException(400, "Invalid webhook payload.")

    if event.get("event") != "payment_link.paid":
        return {
            "ok": True,
            "ignored": event.get("event"),
        }

    try:
        entity = event["payload"]["payment_link"]["entity"]
    except (KeyError, TypeError):
        raise HTTPException(400, "Invalid payment webhook payload.")

    if not isinstance(entity, dict):
        raise HTTPException(400, "Invalid payment link entity.")

    reference = entity.get("reference_id") or ""
    booking_id, separator, tag = reference.rpartition("-")

    if not separator or not booking_id or tag not in ("A", "F", "B"):
        return {
            "ok": True,
            "ignored": "unknown reference",
        }

    if entity.get("status") not in ("paid", "partially_paid"):
        return {
            "ok": True,
            "ignored": "payment link is not paid",
        }

    link_id = entity.get("id")

    if not link_id:
        raise HTTPException(
            400,
            "Payment link ID is missing from the webhook.",
        )

    amount_paise = entity.get("amount_paid")

    if (
        isinstance(amount_paise, bool)
        or not isinstance(amount_paise, int)
        or amount_paise <= 0
    ):
        raise HTTPException(
            400,
            "Invalid payment amount in webhook.",
        )

    amount = amount_paise / 100

    result = await run_in_threadpool(
        _confirm_paid,
        booking_id,
        {"A": "advance", "F": "full", "B": "balance"}[tag],
        amount,
        expected_link_id=link_id,
    )

    return {
        "ok": True,
        "booking_id": booking_id,
        "found": result is not None,
        "confirmed": bool(result and result["confirmed"]),
        "already_confirmed": bool(result and not result["confirmed"]),
    }


# ----------------------------------------------------------------
# Setup page (only on the computer running the app)

class TestEmail(BaseModel):
    to: str = ""


class TestWhatsApp(BaseModel):
    phone: str
    country_code: str = "91"


@app.get("/setup")
def setup_page():
    return FileResponse(STATIC / "setup.html")


@app.get("/api/setup/status")
def setup_status(request: Request):
    _local_only(request)

    try:
        channels = notify.channels_status()
    except Exception:
        log.exception("Could not read setup channel status")
        channels = {}

    return {
        "values": envfile.status(),
        "channels": channels,
    }


@app.post("/api/setup/save")
def setup_save(values: dict, request: Request):
    _local_only(request)

    saved = envfile.save({
        key: value
        for key, value in values.items()
        if isinstance(value, str)
    })

    global llm

    if any(
        key in saved
        for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL")
    ):
        llm = get_llm()

    try:
        channels = notify.channels_status()
    except Exception:
        log.exception("Could not read setup channel status")
        channels = {}

    return {
        "saved": saved,
        "channels": channels,
        "llm_assist": bool(llm),
    }


@app.post("/api/setup/test-email")
def setup_test_email(body: TestEmail, request: Request):
    _local_only(request)

    to = (
        body.to.strip()
        or os.getenv("SMTP_USER", "")
        or os.getenv("BREVO_SENDER_EMAIL", "")
        or os.getenv("OWNER_EMAIL", "")
    )

    if not to:
        raise HTTPException(
            422,
            "Enter a recipient email address or configure an owner/sender email first.",
        )

    return notify.send_email(
        to,
        "Test message from your booking app",
        "If you can read this, automatic email is working.",
        "Booking app",
    )


@app.post("/api/setup/test-whatsapp")
def setup_test_whatsapp(body: TestWhatsApp, request: Request):
    _local_only(request)

    return notify.send_whatsapp(
        digits_for(body.phone, body.country_code),
        "Test message from your booking app: automatic WhatsApp is working.",
    )
