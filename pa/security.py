"""
Security helpers.

Threats this app defends against:
* Strangers texting the number   -> only the owner's phone is served.
* Forged webhook requests        -> Twilio signatures are verified.
* Message floods / runaway costs -> per-hour rate limit on inbound texts.
* Oversized or odd input         -> length cap and control-char stripping.
* Prompt injection via stored data -> the model can only act through the
  validated tools in `pa.tools`; it can't run code or reach the network.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from datetime import datetime, timedelta, timezone

from pa.db import Database

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def normalize_phone(number: str) -> str:
    """Keep '+' and digits only, so '+1 (206) 555-1234' == '+12065551234'."""
    number = (number or "").strip()
    digits = re.sub(r"\D", "", number)
    return ("+" if number.startswith("+") else "") + digits


def is_owner(sender: str, owner_phone: str) -> bool:
    if not owner_phone:
        return False
    return hmac.compare_digest(normalize_phone(sender), normalize_phone(owner_phone))


def sanitize_inbound(text: str, max_chars: int) -> str:
    text = _CONTROL_CHARS.sub("", text or "").strip()
    return text[:max_chars]


def twilio_signature(auth_token: str, url: str, params: dict[str, str]) -> str:
    """Compute Twilio's X-Twilio-Signature for a form-encoded POST.

    Algorithm (per Twilio docs): take the full URL, append each POST
    parameter name and value sorted by name, HMAC-SHA1 with the auth token,
    then base64-encode.
    """
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    digest = hmac.new(auth_token.encode(), payload.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def verify_twilio_signature(auth_token: str, url: str, params: dict[str, str], signature: str) -> bool:
    if not auth_token or not signature:
        return False
    expected = twilio_signature(auth_token, url, params)
    return hmac.compare_digest(expected, signature)


def over_rate_limit(db: Database, limit_per_hour: int) -> bool:
    """True if the owner has sent `limit_per_hour` or more texts in the last hour."""
    since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
    row = db.query_one(
        "SELECT COUNT(*) AS n FROM messages WHERE direction = 'in' AND created_at >= ?", (since,)
    )
    return row["n"] >= limit_per_hour
