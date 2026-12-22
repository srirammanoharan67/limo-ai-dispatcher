"""Click-to-send links for the drafted message. No WhatsApp/email API keys needed:
the links open the person's own WhatsApp or mail app with the text already filled in."""
from urllib.parse import quote


def digits_for(phone: str, country_code: str) -> str:
    d = "".join(c for c in (phone or "") if c.isdigit())
    if len(d) == 10:
        return country_code + d
    if len(d) == 11 and d.startswith("0"):
        return country_code + d[1:]
    return d if len(d) >= 11 else ""


def contact_links(req: dict, dec: dict, cfg: dict) -> dict:
    text = dec.get("draft_reply") or ""
    if not text:
        return {}
    form = req.get("form") or {}
    phone = digits_for(req.get("from_phone") or form.get("phone") or "", cfg["country_code"])
    email = (req.get("from_email") or form.get("email") or "").strip()
    biz = cfg["business"]["name"]
    subject = f"Your {biz} quote" if dec["action"] == "quote" else f"Your booking request with {biz}"
    return {
        "whatsapp": f"https://wa.me/{phone}?text={quote(text, safe='')}",
        "whatsapp_has_number": bool(phone),
        "email": f"mailto:{quote(email, safe='@')}?subject={quote(subject, safe='')}&body={quote(text, safe='')}",
        "email_has_address": bool(email),
    }
