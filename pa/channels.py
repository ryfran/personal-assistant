"""
Delivery channels: how texts physically reach the user's phone.

`Channel` is the interface; the rest of the app never talks to Twilio
directly. To support another provider (or email, Signal...), add a
subclass and a branch in `make_channel`.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod

import requests

from pa.config import Settings

log = logging.getLogger(__name__)

# Twilio concatenates long SMS automatically up to 1600 characters.
MAX_SMS_CHARS = 1600


def split_message(body: str, limit: int = MAX_SMS_CHARS) -> list[str]:
    """Split a long text at paragraph (then line, then word) boundaries."""
    if len(body) <= limit:
        return [body]
    chunks: list[str] = []
    current = ""
    for para in body.split("\n\n"):
        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            chunks.append(current)
        # A single paragraph that is itself too long: hard-wrap it on spaces.
        while len(para) > limit:
            cut = para.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            chunks.append(para[:cut])
            para = para[cut:].lstrip()
        current = para
    if current:
        chunks.append(current)
    return chunks


class Channel(ABC):
    @abstractmethod
    def send(self, to: str, body: str) -> None:
        """Deliver `body` to phone number `to`. Raises on failure."""


class ConsoleChannel(Channel):
    """Prints messages to the terminal - for development and demos."""

    def __init__(self, printer=print):
        self.printer = printer
        self.sent: list[tuple[str, str]] = []   # handy in tests

    def send(self, to: str, body: str) -> None:
        self.sent.append((to, body))
        self.printer(f"\n--- SMS to {to or 'you'} ---\n{body}\n---------------")


class TwilioChannel(Channel):
    """Sends SMS through Twilio's REST API.

    With a Messaging Service SID, messages are sent through the service
    (required/recommended once an A2P 10DLC campaign is attached to it);
    otherwise they're sent directly from `from_number`.
    """

    API = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"

    def __init__(self, account_sid: str, auth_token: str, from_number: str, session=None,
                 messaging_service_sid: str = ""):
        self.account_sid = account_sid
        self._auth_token = auth_token
        self.from_number = from_number
        self.messaging_service_sid = messaging_service_sid
        self.session = session or requests.Session()

    def _sender(self) -> dict[str, str]:
        if self.messaging_service_sid:
            return {"MessagingServiceSid": self.messaging_service_sid}
        return {"From": self.from_number}

    def send(self, to: str, body: str) -> None:
        for chunk in split_message(body):
            resp = self.session.post(
                self.API.format(sid=self.account_sid),
                data={"To": to, **self._sender(), "Body": chunk},
                auth=(self.account_sid, self._auth_token),
                timeout=20,
            )
            if resp.status_code >= 300:
                # Don't log the body of the message; the status is enough to debug.
                log.error("Twilio send failed: HTTP %s %s", resp.status_code, resp.text[:300])
                resp.raise_for_status()


def make_channel(settings: Settings) -> Channel:
    if settings.channel == "twilio":
        return TwilioChannel(
            settings.twilio_account_sid,
            settings.twilio_auth_token,
            settings.twilio_from_number,
            messaging_service_sid=settings.twilio_messaging_service_sid,
        )
    return ConsoleChannel()
