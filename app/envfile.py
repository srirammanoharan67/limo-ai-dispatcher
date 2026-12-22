"""Reads and writes the .env settings file for the Setup page (so nobody has to edit it by hand)."""
import os
import re
from pathlib import Path

from .regions import BASE

SECRET = {"BREVO_API_KEY", "SMTP_PASSWORD", "TWILIO_AUTH_TOKEN", "WHATSAPP_TOKEN", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET", "ADMIN_KEY", "LLM_API_KEY"}
ALLOWED = ["BREVO_API_KEY", "BREVO_SENDER_EMAIL", "OWNER_EMAIL", "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "WHATSAPP_PROVIDER", "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN",
           "TWILIO_WHATSAPP_FROM", "WHATSAPP_TOKEN", "WHATSAPP_PHONE_ID", "RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET",
           "RAZORPAY_WEBHOOK_SECRET", "ADMIN_KEY", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"]


def env_path() -> Path:
    return Path(os.getenv("ENV_FILE") or BASE / ".env")


def _quote(v: str) -> str:
    if re.search(r"[\s#\"'\\]", v):
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return v


def status() -> dict:
    """What is set. Secret values are never sent to the browser."""
    out = {}
    for k in ALLOWED:
        v = os.getenv(k, "")
        out[k] = {"set": bool(v), "value": "" if k in SECRET else v}
    return out


def save(updates: dict) -> list:
    """updates: KEY -> new text. For secret fields an empty text means 'keep what is saved'; '__clear__' removes it."""
    clean = {}
    for k, v in updates.items():
        if k not in ALLOWED or not isinstance(v, str):
            continue
        v = v.strip()
        if k == "SMTP_PASSWORD":
            v = v.replace(" ", "")          # Google shows app passwords in groups of four letters
        if k in SECRET and v == "":
            continue
        clean[k] = "" if v == "__clear__" else v
    path = env_path()
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()
    elif (BASE / ".env.example").exists():
        lines = (BASE / ".env.example").read_text(encoding="utf-8").splitlines()
    else:
        lines = []
    done, out = set(), []
    for ln in lines:
        m = re.match(r"\s*([A-Z_]+)\s*=", ln)
        if m and m.group(1) in clean:
            out.append(f"{m.group(1)}={_quote(clean[m.group(1)])}")
            done.add(m.group(1))
        else:
            out.append(ln)
    out += [f"{k}={_quote(v)}" for k, v in clean.items() if k not in done]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    for k, v in clean.items():
        if v == "":
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    return sorted(clean)
