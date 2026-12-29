"""
The Assistant: wires storage, channel, commands and agent together.

    inbound text --> handle_inbound() --> command or agent --> reply text
    scheduler    --> send_daily_reminder() --> channel
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import date, datetime
from importlib import resources
from zoneinfo import ZoneInfo

from pa import __version__, commands, consent, store
from pa.agent import handle_request
from pa.channels import Channel, make_channel
from pa.config import Settings
from pa.db import Database
from pa.reminder import DEFAULT_GREETING, DEFAULT_SIGNOFF, build_reminder
from pa.sections import load_plugins
from pa.security import is_owner, over_rate_limit, sanitize_inbound

log = logging.getLogger(__name__)

RATE_LIMIT_REPLY = "You've sent a lot of texts in the last hour - give me a break and try again soon."


def seed_defaults(db: Database, settings: Settings) -> bool:
    """Set up a brand-new instance with the default sections. Idempotent.

    Returns True if seeding happened (i.e. the instance was new).
    """
    if db.get_meta("initialized") == "1":
        return False
    db.set_meta("send_time", settings.default_send_time)
    db.set_meta("timezone", settings.default_timezone)
    db.set_meta("greeting", DEFAULT_GREETING)
    db.set_meta("signoff", DEFAULT_SIGNOFF)
    db.set_meta("paused", "0")
    db.set_meta("created_with_version", __version__)

    store.add_section(db, "networking", "Networking", source="seed")
    store.add_section(db, "quote", "Quote of the Day", position="bottom", source="seed")
    quotes = json.loads(resources.files("pa.data").joinpath("quotes.json").read_text(encoding="utf-8"))
    for q in quotes:
        store.add_item(db, "quote_of_the_day", q["text"], q.get("attribution"), source="seed")

    db.set_meta("initialized", "1")
    return True


class Assistant:
    def __init__(self, settings: Settings, db: Database | None = None,
                 channel: Channel | None = None, llm=None):
        self.settings = settings
        self.db = db or Database(settings.db_path)
        self.channel = channel or make_channel(settings)
        self.llm = llm
        if self.llm is None and settings.llm_enabled:
            from pa.llm import LLMClient
            self.llm = LLMClient(settings.llm_model, settings.llm_effort)
        seed_defaults(self.db, settings)
        loaded = load_plugins(settings.plugins_dir)
        if loaded:
            log.info("Loaded plugins: %s", ", ".join(loaded))
        # Serialise inbound handling so two texts can't interleave changes.
        self._inbound_lock = threading.Lock()

    # ------------------------------------------------------------- time
    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.db.get_meta("timezone") or self.settings.default_timezone)

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def today(self) -> date:
        return self.now().date()

    # ------------------------------------------------- type 1: reminder
    def preview(self) -> str:
        return build_reminder(self.db, self.today(), commit=False, llm=self.llm)

    def send_daily_reminder(self, today: date | None = None, force: bool = False) -> str | None:
        """Build and send today's reminder. Returns the text, or None if skipped."""
        today = today or self.today()
        # Consent is never bypassed, not even with force=True.
        if not consent.is_opted_in(self.db):
            log.info("Owner hasn't opted in by text (JOIN) yet; not sending")
            return None
        if not force:
            if self.db.get_meta("paused") == "1":
                log.info("Daily message paused; skipping")
                return None
            if self.db.get_meta("last_sent_date") == today.isoformat():
                return None
        # Build the message once per day. If delivery fails, retries resend the
        # same text instead of rebuilding it, which would rotate quotes again,
        # re-pick connections and make new AI calls each time.
        if not force and self.db.get_meta("pending_reminder_date") == today.isoformat():
            body = self.db.get_meta("pending_reminder_body") or ""
        else:
            body = build_reminder(self.db, today, commit=True, llm=self.llm)
            self.db.set_meta("pending_reminder_date", today.isoformat())
            self.db.set_meta("pending_reminder_body", body)
        self.channel.send(self.settings.owner_phone, body)
        self.db.log_message("out", "reminder", body)
        self.db.set_meta("last_sent_date", today.isoformat())
        return body

    def reminder_due(self) -> bool:
        """True if it's past today's send time and today's message hasn't gone out."""
        now = self.now()
        send_time = self.db.get_meta("send_time") or self.settings.default_send_time
        hh, mm = (int(x) for x in send_time.split(":"))
        return (
            (now.hour, now.minute) >= (hh, mm)
            and self.db.get_meta("last_sent_date") != now.date().isoformat()
            and self.db.get_meta("paused") != "1"
            and consent.is_opted_in(self.db)
        )

    # ---------------------------------------- types 2 & 3: request/response
    def handle_inbound(self, sender: str, body: str) -> str | None:
        """Process one incoming text; return the reply (None = don't reply)."""
        if not is_owner(sender, self.settings.owner_phone):
            # Never reveal anything to unknown numbers; just log and ignore.
            log.warning("Ignored text from unauthorised number ending %s", sender[-4:])
            return None
        text = sanitize_inbound(body, self.settings.max_inbound_chars)
        if not text:
            return None

        with self._inbound_lock:
            # Opt-outs are honoured even when rate-limited, and never answered
            # (Twilio sends the confirmation itself).
            if consent.keyword(text) in consent.STOP_KEYWORDS:
                consent.handle_consent(self.db, text)
                self.db.log_message("in", "consent", text)
                return None
            if over_rate_limit(self.db, self.settings.rate_limit_per_hour):
                return RATE_LIMIT_REPLY
            handled, reply = consent.handle_consent(self.db, text)
            if handled:
                self.db.log_message("in", "consent", text)
                if reply:
                    self.db.log_message("out", "consent", reply)
                return reply
            today = self.today()
            reply = commands.try_handle(self.db, text, today, self.llm is not None, llm=self.llm)
            # The inbound text is logged only after handling, so the agent's
            # "recent texts" context doesn't contain the new text twice.
            if reply is None and self.llm is not None:
                result = handle_request(self.db, self.llm, text, today, str(self.tz))
                reply = result.reply
            elif reply is None:
                reply = "I didn't understand that. " + commands.HELP_TEXT
            self.db.log_message("in", "request", text)
            self.db.log_message("out", "response", reply)
            return reply

    def reply_to(self, sender: str, body: str) -> str | None:
        """Handle a text and send the reply through the channel."""
        reply = self.handle_inbound(sender, body)
        if reply:
            self.channel.send(sender, reply)
        return reply
