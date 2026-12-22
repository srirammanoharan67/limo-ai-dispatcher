"""Automatic email + WhatsApp sending. Every channel is optional and configured with environment variables
(put them in a .env file). If a channel is not configured it is reported as 'skipped', never an error.

Email     BREVO_API_KEY + BREVO_SENDER_EMAIL   (HTTPS, free 300/day, works on free hosting like Render)
          or SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD   (Gmail App Password; blocked on Render's free tier)
          OWNER_EMAIL: optional, gets a copy of every new booking with a one-click WhatsApp link
WhatsApp  WHATSAPP_PROVIDER=twilio  + TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_WHATSAPP_FROM (e.g. +14155238886)
          WHATSAPP_PROVIDER=meta    + WHATSAPP_TOKEN, WHATSAPP_PHONE_ID   (Meta WhatsApp Cloud API)"""
import logging
import os
import smtplib
from email.message import EmailMessage

import httpx

log = logging.getLogger("uvicorn.error")


def _env(k):
    return (os.getenv(k) or "").strip()


def brevo_ready():
    return bool(_env("BREVO_API_KEY") and _env("BREVO_SENDER_EMAIL"))


def smtp_ready():
    return bool(_env("SMTP_HOST") and _env("SMTP_USER") and _env("SMTP_PASSWORD"))


def email_ready():
    return brevo_ready() or smtp_ready()


def whatsapp_provider():
    p = _env("WHATSAPP_PROVIDER").lower()
    if p == "twilio" and _env("TWILIO_ACCOUNT_SID") and _env("TWILIO_AUTH_TOKEN") and _env("TWILIO_WHATSAPP_FROM"):
        return "twilio"
    if p == "meta" and _env("WHATSAPP_TOKEN") and _env("WHATSAPP_PHONE_ID"):
        return "meta"
    return None


def channels_status():
    from .payments import configured as pay_ready
    return {"email": email_ready(), "whatsapp": whatsapp_provider(), "payments": pay_ready()}


def send_email(to: str, subject: str, body: str, from_name: str) -> dict:
    if not email_ready():
        return {"status": "skipped", "detail": "email is not set up on the server"}
    if not to:
        return {"status": "skipped", "detail": "no email address entered"}
    if brevo_ready():
        try:
            r = httpx.post("https://api.brevo.com/v3/smtp/email", timeout=20,
                           headers={"api-key": _env("BREVO_API_KEY"), "accept": "application/json"},
                           json={"sender": {"name": from_name, "email": _env("BREVO_SENDER_EMAIL")}, "to": [{"email": to}],
                                 "subject": subject, "textContent": body})
            r.raise_for_status()
            return {"status": "sent", "detail": to}
        except Exception as e:
            log.warning("Brevo email failed for %s: %s", to, str(e)[:160])
            # If SMTP is also configured, use it as a fallback; otherwise report the real failure.
            if not smtp_ready():
                return {"status": "failed", "detail": str(e)[:160]}
    try:
        msg = EmailMessage()
        msg["From"] = f"{from_name} <{_env('SMTP_USER')}>"
        msg["To"], msg["Subject"] = to, subject
        msg.set_content(body)
        with smtplib.SMTP(_env("SMTP_HOST"), int(_env("SMTP_PORT") or 587), timeout=20) as s:
            s.starttls()
            s.login(_env("SMTP_USER"), _env("SMTP_PASSWORD"))
            s.send_message(msg)
        return {"status": "sent", "detail": to}
    except Exception as e:
        return {"status": "failed", "detail": str(e)[:160]}


def send_whatsapp(digits: str, body: str) -> dict:
    prov = whatsapp_provider()
    if not prov:
        return {"status": "skipped", "detail": "WhatsApp is not set up on the server"}
    if not digits:
        return {"status": "skipped", "detail": "no phone number entered"}
    try:
        if prov == "twilio":
            r = httpx.post(f"https://api.twilio.com/2010-04-01/Accounts/{_env('TWILIO_ACCOUNT_SID')}/Messages.json",
                           auth=(_env("TWILIO_ACCOUNT_SID"), _env("TWILIO_AUTH_TOKEN")), timeout=20,
                           data={"From": "whatsapp:" + _env("TWILIO_WHATSAPP_FROM"), "To": f"whatsapp:+{digits}", "Body": body})
        else:
            r = httpx.post(f"https://graph.facebook.com/v20.0/{_env('WHATSAPP_PHONE_ID')}/messages", timeout=20,
                           headers={"Authorization": f"Bearer {_env('WHATSAPP_TOKEN')}"},
                           json={"messaging_product": "whatsapp", "to": digits, "type": "text", "text": {"body": body}})
        r.raise_for_status()
        return {"status": "sent", "detail": "+" + digits}
    except Exception as e:
        return {"status": "failed", "detail": str(e)[:160]}


def deliver(text: str, subject: str, to_email: str, to_digits: str, business: str) -> dict:
    out = {"whatsapp": send_whatsapp(to_digits, text), "email": send_email(to_email, subject, text, business)}
    for ch, x in out.items():
        log.info("%s to %s: %s (%s)", ch, to_email if ch == "email" else to_digits, x["status"], x["detail"])
    return out


def send_owner_copy(subject: str, body: str, business: str) -> dict:
    """A copy of each new booking for the owner, so the WhatsApp message can be sent with one click."""
    to = _env("OWNER_EMAIL")
    return send_email(to, subject, body, business) if to else {"status": "skipped", "detail": "no owner email"}
