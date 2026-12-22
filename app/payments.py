"""Razorpay Payment Links integration. Test keys are safe for end-to-end testing."""
import logging
import os
import time

import httpx

log = logging.getLogger("uvicorn.error")


def configured() -> bool:
    return bool(os.getenv("RAZORPAY_KEY_ID") and os.getenv("RAZORPAY_KEY_SECRET"))


def _auth():
    return os.environ["RAZORPAY_KEY_ID"], os.environ["RAZORPAY_KEY_SECRET"]


def _create(cfg, reference, amount, customer, description, hold_hours=24):
    try:
        payload = {
            "amount": int(round(float(amount) * 100)),
            "currency": "INR",
            "accept_partial": False,
            "reference_id": reference,
            "description": description[:250],
            "customer": customer,
            "notify": {"sms": False, "email": False},
            "reminder_enable": False,
            "expire_by": int(time.time() + max(1, int(hold_hours)) * 3600),
            "notes": {"booking_id": reference.rsplit("-", 1)[0]},
        }
        r = httpx.post(
            "https://api.razorpay.com/v1/payment_links",
            timeout=20,
            auth=_auth(),
            json=payload,
        )
        r.raise_for_status()
        j = r.json()
        return {"url": j.get("short_url"), "id": j.get("id")} if j.get("short_url") and j.get("id") else None
    except Exception as exc:
        log.warning("Razorpay payment-link creation failed: %s", str(exc)[:180])
        return None


def create_payment_links(cfg: dict, booking_id: str, deposit: float, total: float, name: str, email: str,
                         digits: str, hold_hours: int = 24):
    """Create advance and (when different) full-payment links for an INR booking."""
    if cfg["currency"] != "INR" or not configured():
        return None

    customer = {
        k: v for k, v in {
            "name": name,
            "email": email,
            "contact": ("+" + digits) if digits else "",
        }.items() if v
    }

    adv = _create(
        cfg, f"{booking_id}-A", deposit, customer,
        f"Advance for booking {booking_id}", hold_hours,
    )
    if not adv:
        return None

    full = (
        _create(
            cfg, f"{booking_id}-F", total, customer,
            f"Full payment for booking {booking_id}", hold_hours,
        )
        if total > deposit else None
    )
    return {"adv": adv, "full": full}


def fetch_link(link_id: str):
    """Return the current payment-link status and amount paid (rupees), or None on provider failure."""
    if not link_id or not configured():
        return None

    try:
        r = httpx.get(
            f"https://api.razorpay.com/v1/payment_links/{link_id}",
            timeout=20,
            auth=_auth(),
        )
        r.raise_for_status()
        j = r.json()

        return {
            "status": j.get("status"),
            "amount_paid": (j.get("amount_paid") or 0) / 100,
            "id": j.get("id"),
        }
    except Exception as exc:
        log.warning(
            "Razorpay payment-link lookup failed for %s: %s",
            link_id,
            str(exc)[:160],
        )
        return None


def cancel_link(link_id: str):
    """Cancel a Razorpay link and return a verified outcome."""
    if not link_id:
        return {
            "status": "not_applicable",
            "detail": "No payment link was created.",
        }

    if not configured():
        return {
            "status": "skipped",
            "detail": "Razorpay credentials are not configured.",
        }

    # Check the current state before attempting cancellation.
    current = fetch_link(link_id)

    if current is None:
        return {
            "status": "unknown",
            "detail": "Could not check the payment link with Razorpay.",
        }

    current_status = (current.get("status") or "").lower()

    if current_status == "cancelled":
        return {
            "status": "cancelled",
            "detail": "Razorpay confirms that the link is cancelled.",
        }

    if current_status == "expired":
        return {
            "status": "expired",
            "detail": "Razorpay confirms that the link has expired.",
        }

    if current_status in ("paid", "partially_paid"):
        return {
            "status": "paid",
            "detail": (
                "The link has already received payment"
                + (
                    f" of ₹{current.get('amount_paid', 0):.2f}."
                    if current.get("amount_paid") is not None else "."
                )
                + " It cannot be cancelled. Check the payment in Razorpay."
            ),
        }

    if current_status != "created":
        return {
            "status": "unknown",
            "detail": f"Razorpay returned an unexpected link status: {current_status or 'empty'}.",
        }

    try:
        response = httpx.post(
            f"https://api.razorpay.com/v1/payment_links/{link_id}/cancel",
            timeout=20,
            auth=_auth(),
        )

        if response.is_success:
            try:
                result = response.json()
            except ValueError:
                result = {}

            returned_status = (result.get("status") or "").lower()

            if returned_status == "cancelled":
                return {
                    "status": "cancelled",
                    "detail": "Razorpay confirmed that the link is cancelled.",
                }

        # Verify the provider's state after the cancellation request.
        verified = fetch_link(link_id)

        if verified:
            verified_status = (verified.get("status") or "").lower()

            if verified_status == "cancelled":
                return {
                    "status": "cancelled",
                    "detail": "Razorpay confirms that the link is cancelled.",
                }

            if verified_status == "paid":
                return {
                    "status": "paid",
                    "detail": "The link was paid before cancellation could complete.",
                }

            if verified_status == "partially_paid":
                return {
                    "status": "paid",
                    "detail": "The link received a partial payment and could not be cancelled.",
                }

            if verified_status == "expired":
                return {
                    "status": "expired",
                    "detail": "Razorpay confirms that the link has expired.",
                }

        detail = (
            f"Razorpay cancellation request returned HTTP {response.status_code}."
            if response.is_error
            else "Razorpay did not confirm that the link was cancelled."
        )

        return {
            "status": "failed",
            "detail": detail,
        }

    except Exception as exc:
        log.warning(
            "Razorpay payment-link cancellation failed for %s: %s",
            link_id,
            str(exc)[:160],
        )

        # A network error can happen after Razorpay processed the request.
        # Check once more before reporting failure.
        verified = fetch_link(link_id)

        if verified and (verified.get("status") or "").lower() == "cancelled":
            return {
                "status": "cancelled",
                "detail": "Razorpay confirms that the link is cancelled.",
            }

        return {
            "status": "failed",
            "detail": "The cancellation could not be verified. Check the Razorpay dashboard.",
        }
