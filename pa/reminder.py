"""
Builds the daily reminder (message type 1) from the enabled sections.

    <greeting line>

    <section 1>

    <section 2>
    ...

A section that has nothing to say today (e.g. nobody is due for a
networking nudge) is simply left out.
"""

from __future__ import annotations

import logging
from datetime import date

from pa.db import Database
from pa.sections import RenderContext
from pa.store import list_sections

log = logging.getLogger(__name__)

DEFAULT_GREETING = "Good morning! It's {weekday}, {month} {day}."
# US carriers expect recurring texts to say how to get help and opt out.
DEFAULT_SIGNOFF = "Reply HELP for help, STOP to opt out."
GREETING_FIELDS = ("weekday", "month", "day", "year")


def format_greeting(template: str, today: date) -> str:
    """Fill the greeting placeholders. Unknown placeholders are left as-is,
    so a typo in a user-written greeting can't crash the daily message."""
    values = {
        "weekday": today.strftime("%A"),
        "month": today.strftime("%B"),
        "day": str(today.day),
        "year": str(today.year),
    }
    out = template
    for name, value in values.items():
        out = out.replace("{" + name + "}", value)
    return out


def build_reminder(db: Database, today: date, *, commit: bool = False, llm=None) -> str:
    """Render the full reminder text.

    commit=False gives a side-effect-free preview. commit=True is used when
    the message is really sent: sections may then record state (which
    connections were suggested, which quote was shown).
    """
    ctx = RenderContext(db=db, today=today, commit=commit, llm=llm)
    parts: list[str] = []

    greeting = db.get_meta("greeting", DEFAULT_GREETING) or ""
    if greeting:
        parts.append(format_greeting(greeting, today))

    for record in list_sections(db, include_disabled=False):
        try:
            text = record.build().render(ctx)
        except Exception:
            # One broken section (e.g. a buggy plugin) must not stop the rest.
            log.exception("Section %s failed to render", record.key)
            continue
        if text:
            parts.append(text)

    if len(parts) <= 1:
        parts.append("Nothing scheduled today. Text me to add sections or connections.")

    signoff = db.get_meta("signoff", "") or ""
    if signoff:
        parts.append(signoff)
    return "\n\n".join(parts)
