"""
A tiny background scheduler for the daily reminder.

Every `interval` seconds it asks the Assistant whether today's message is
due (past the send time and not yet sent). The "already sent" date is
stored in the database, so restarts never cause a double send, and if the
computer was asleep at send time the message goes out as soon as it wakes.

If sending fails (e.g. the SMS provider rejects it), retries back off
exponentially - 1, 2, 4 ... minutes, capped at `max_backoff` - so a
persistent problem doesn't hammer the provider.
"""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger(__name__)


class ReminderScheduler:
    def __init__(self, assistant, interval: float = 30.0, base_backoff: float = 60.0,
                 max_backoff: float = 3600.0, clock=time.monotonic):
        self.assistant = assistant
        self.interval = interval
        self.base_backoff = base_backoff
        self.max_backoff = max_backoff
        self.clock = clock
        self.failures = 0
        self._retry_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> bool:
        """Check once; send if due. Returns True if a message was sent."""
        if self.clock() < self._retry_at:
            return False  # still backing off after a failure
        try:
            if self.assistant.reminder_due():
                sent = self.assistant.send_daily_reminder()
                if sent:
                    log.info("Daily reminder sent")
                self.failures = 0
                return bool(sent)
        except Exception:
            self.failures += 1
            delay = min(self.base_backoff * 2 ** (self.failures - 1), self.max_backoff)
            self._retry_at = self.clock() + delay
            log.exception("Failed to send daily reminder (attempt %d); retrying in %ds",
                          self.failures, delay)
        return False

    def _run(self) -> None:
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.interval)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="reminder-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
