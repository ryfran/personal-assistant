"""
Fast, rule-based handling of common texts - no language model needed.

These cover the everyday replies (confirming a contact, previewing the
message, pausing) so they are instant, free and work even without an API
key. Anything not recognised returns None and is passed to the agent.

Recognised texts (case-insensitive):
  HELP | INFO | ?               - registered help line + short command list
  COMMANDS                      - detailed command list
  PREVIEW | TODAY               - show today's message (without sending)
  DONE 1 | DONE 1 2 | DONE Jane - confirm you reached out
  CONNECTIONS                   - list connections and when they're due
  SECTIONS                      - list sections of the daily message
  PAUSE | RESUME                - stop / restart the daily message

Only when no language model is configured (otherwise the agent handles
these more flexibly):
  ADD Jane Smith, jane@x.com, every 30 days, high priority
  REMOVE Jane Smith
"""

from __future__ import annotations

import re
from datetime import date

from pa import store
from pa.consent import HELP_COMPLIANCE, HELP_KEYWORDS
from pa.db import Database
from pa.reminder import build_reminder

HELP_TEXT = """\
Things you can text me:
DONE 1 (or DONE Jane Smith) - log that you reached out
PREVIEW - see today's message
CONNECTIONS / SECTIONS - see what's set up
PAUSE / RESUME - stop or restart daily texts
STOP - unsubscribe completely (JOIN to rejoin)"""

HELP_LLM_EXTRA = """
Or just ask, e.g. "add Sam Lee, sam@x.com, every 2 months" or "move the quote to the top\""""

HELP_NO_LLM_EXTRA = """
ADD Jane Smith, jane@x.com, every 30 days, high priority
REMOVE Jane Smith"""

HELP_COMMANDS_LLM = "Commands: DONE 1, PREVIEW, CONNECTIONS, SECTIONS, PAUSE/RESUME. Or just ask me in plain English."
HELP_COMMANDS_NO_LLM = (
    "Commands: DONE 1, PREVIEW, CONNECTIONS, SECTIONS, PAUSE/RESUME, ADD Name, REMOVE Name. "
    "Text COMMANDS for details."
)


def help_reply(llm_available: bool) -> str:
    """The HELP response: the carrier-registered line, then a short command list."""
    return HELP_COMPLIANCE + "\n" + (HELP_COMMANDS_LLM if llm_available else HELP_COMMANDS_NO_LLM)

_DONE_RE = re.compile(r"^(?:done|did|contacted|reached out to)\s*[:\-]?\s*(.+)$", re.IGNORECASE)
_ADD_RE = re.compile(r"^add\s+(?:connection\s+|contact\s+)?(.+)$", re.IGNORECASE)
_REMOVE_RE = re.compile(r"^(?:remove|delete)\s+(?:connection\s+|contact\s+)?(.+)$", re.IGNORECASE)
_EVERY_RE = re.compile(r"^every\s+(\d+)\s*(day|week|month)s?$", re.IGNORECASE)
_NAMED_FREQ = {"weekly": 7, "biweekly": 14, "monthly": 30, "quarterly": 91, "yearly": 365, "annually": 365}
_UNIT_DAYS = {"day": 1, "week": 7, "month": 30}
_PRIORITY_RE = re.compile(r"^(high|normal|medium|low)(?:\s+priority)?$", re.IGNORECASE)
_NUMS_RE = re.compile(r"^\d+(?:\s*(?:,|and|&|\s)\s*\d+)*$", re.IGNORECASE)


def _split_names(text: str) -> list[str]:
    return [p.strip() for p in re.split(r",|\band\b|&", text) if p.strip()]


def _done(db: Database, arg: str, today: date, llm_available: bool) -> str | None:
    arg = arg.strip().rstrip(".!")
    names: list[str] = []
    if _NUMS_RE.match(arg):
        prompts = {p["item_number"]: p["ref_id"] for p in store.latest_prompts(db)}
        if not prompts:
            return "I haven't suggested anyone yet, so I'm not sure who that number is. Try DONE <name>."
        for num in (int(n) for n in re.findall(r"\d+", arg)):
            if num not in prompts:
                return f"There was no #{num} in the last list."
            row = db.query_one("SELECT name FROM connections WHERE id = ?", (prompts[num],))
            if row:
                names.append(row["name"])
    else:
        names = _split_names(arg)
        # If this doesn't look like plain names (e.g. "done talking to Jane
        # about the job"), let the agent interpret it.
        for name in names:
            try:
                store.get_connection(db, name)
            except store.NotFound as exc:
                return None if llm_available else str(exc)

    done = [store.mark_contacted(db, n, today, source="command")["name"] for n in names]
    if not done:
        return None
    return f"Nice work! Logged contact with {', '.join(done)}."


def _add(db: Database, arg: str) -> str:
    """Parse 'Name, contact, every N days, high priority' (any order after the name)."""
    parts = [p.strip() for p in arg.split(",") if p.strip()]
    name, fields = parts[0], {"frequency_days": 30, "priority": 2}
    notes = []
    for part in parts[1:]:
        low = part.lower()
        if m := _EVERY_RE.match(part):
            fields["frequency_days"] = int(m.group(1)) * _UNIT_DAYS[m.group(2).lower()]
        elif low in _NAMED_FREQ:
            fields["frequency_days"] = _NAMED_FREQ[low]
        elif m := _PRIORITY_RE.match(part):
            fields["priority"] = m.group(1).lower()
        elif "@" in part or sum(c.isdigit() for c in part) >= 7 or "linkedin" in low:
            fields["contact_info"] = part
        else:
            notes.append(part)
    if notes:
        fields["notes"] = "; ".join(notes)
    try:
        row = store.add_connection(db, name, source="command", **fields)
    except store.ValidationError as exc:
        return str(exc)
    return f"Added {row['name']} - I'll nudge you every {row['frequency_days']} days."


def _connections(db: Database, today: date) -> str:
    rows = store.list_connections(db)
    if not rows:
        return "No connections yet. Text e.g. \"add Jane Smith, jane@x.com, every 30 days\"."
    lines = []
    for r in rows:
        if r["last_contacted"]:
            due_in = r["frequency_days"] - (today - date.fromisoformat(r["last_contacted"])).days
            status = "due now" if due_in <= 0 else f"due in {due_in}d"
        else:
            status = "never contacted"
        lines.append(f"{r['name']} - every {r['frequency_days']}d, {status}")
    return "\n".join(lines)


def _sections(db: Database) -> str:
    rows = store.list_sections(db)
    if not rows:
        return "No sections yet."
    return "\n".join(
        f"{i}. {r.title} ({r.type})" + ("" if r.enabled else " - off") for i, r in enumerate(rows, 1)
    )


def try_handle(db: Database, text: str, today: date, llm_available: bool, llm=None) -> str | None:
    """Return a reply if `text` is a recognised command, else None."""
    t = text.strip()
    low = t.lower().rstrip(".!")

    if low in HELP_KEYWORDS:
        return help_reply(llm_available)
    if low in ("commands", "command list"):
        return HELP_TEXT + (HELP_LLM_EXTRA if llm_available else HELP_NO_LLM_EXTRA)
    if low in ("preview", "today"):
        return build_reminder(db, today, commit=False, llm=llm)
    if low in ("connections", "contacts", "list connections"):
        return _connections(db, today)
    if low in ("sections", "list sections"):
        return _sections(db)
    if low in ("pause", "resume"):
        db.set_meta("paused", "1" if low == "pause" else "0")
        db.log_change("command", "update_settings", {"fields": ["paused"]})
        return "Daily messages paused. Text RESUME to restart." if low == "pause" else "Daily messages resumed."

    m = _DONE_RE.match(t)
    if m:
        return _done(db, m.group(1), today, llm_available)

    if not llm_available:
        if m := _ADD_RE.match(t):
            return _add(db, m.group(1))
        if m := _REMOVE_RE.match(t):
            try:
                return f"Removed {store.remove_connection(db, m.group(1), source='command')['name']}."
            except store.NotFound as exc:
                return str(exc)
    return None
