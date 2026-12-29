"""
SMS consent (opt-in / opt-out).

The daily reminder is only ever sent after the owner has opted in BY TEXT,
by texting JOIN (or SUBSCRIBE) to the assistant's number. That gives a clear,
documented "via text" opt-in for carrier verification, and the confirmation
reply carries the disclosures carriers expect.

Opt-out words follow Twilio's defaults. With Twilio's opt-out management
switched on (the default), Twilio itself replies to STOP/START/HELP, so the
app records the change but sends nothing back: a reply to an opted-out
number would be blocked anyway.

Consent state lives in the meta table:
  opted_in     "1" or "0" (missing = never opted in)
  opted_in_at  ISO timestamp of the latest opt-in
"""

from __future__ import annotations

from pa.db import Database, utc_now_iso

# Our own opt-in keywords. (START is reserved by Twilio for re-subscribing.)
JOIN_KEYWORDS = {"join", "subscribe"}
# Twilio's default opt-out and opt-in keywords.
STOP_KEYWORDS = {"stop", "stopall", "unsubscribe", "cancel", "end", "quit", "revoke", "optout"}
RESTART_KEYWORDS = {"start", "unstop", "yes"}
HELP_KEYWORDS = {"help", "info", "?"}

# Registered with the carrier as the HELP response: every HELP reply starts
# with exactly this line (see docs/toll_free_verification.txt).
HELP_COMPLIANCE = (
    "Personal Assistant: your personal daily reminder service. Up to about 10 msgs/day. "
    "Msg & data rates may apply. Reply STOP to opt out."
)
HELP_NOT_SUBSCRIBED = HELP_COMPLIANCE + "\nText JOIN to start your daily reminder."

OPT_IN_CONFIRMATION = (
    "Personal Assistant: You're subscribed to 1 daily reminder text plus replies to "
    "your messages. Msg & data rates may apply. Reply HELP for help, STOP to opt out."
)
ALREADY_SUBSCRIBED = "You're already subscribed. Text HELP to see what I can do."
NOT_SUBSCRIBED = (
    "Personal Assistant: Text JOIN to start receiving your daily reminder. "
    "Msg & data rates may apply. Reply STOP to opt out."
)


def keyword(text: str) -> str:
    """The text as a bare keyword, e.g. ' Stop. ' -> 'stop'."""
    return text.strip().strip(".!").lower()


def is_opted_in(db: Database) -> bool:
    return db.get_meta("opted_in") == "1"


def set_opted_in(db: Database, value: bool, source: str) -> None:
    db.set_meta("opted_in", "1" if value else "0")
    if value:
        db.set_meta("opted_in_at", utc_now_iso())
    db.log_change(source, "opt_in" if value else "opt_out", {})


def handle_consent(db: Database, text: str) -> tuple[bool, str | None]:
    """Process consent keywords and gate un-subscribed users.

    Returns (handled, reply). If handled is False, the text should be
    processed normally. A reply of None means "send nothing back".
    """
    word = keyword(text)
    if word in STOP_KEYWORDS:
        set_opted_in(db, False, source="sms")
        return True, None                       # Twilio sends the opt-out confirmation
    if word in RESTART_KEYWORDS:
        set_opted_in(db, True, source="sms")
        return True, None                       # Twilio sends the re-subscribe confirmation
    if word in JOIN_KEYWORDS:
        if is_opted_in(db):
            return True, ALREADY_SUBSCRIBED
        set_opted_in(db, True, source="sms")
        return True, OPT_IN_CONFIRMATION
    if not is_opted_in(db):
        if word in HELP_KEYWORDS:
            return True, HELP_NOT_SUBSCRIBED
        return True, NOT_SUBSCRIBED
    return False, None
