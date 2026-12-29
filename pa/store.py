"""
Data-access layer: all reads and writes of sections, connections and list
items go through here.

Both ways of changing the app - simple text commands and language-model
tool calls - call these functions, so validation and change-logging happen
in exactly one place. Each mutating function takes a `source` string
("command", "llm", "cli", "seed") that is recorded in the change log.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from typing import Any

from pa.db import Database, utc_now_iso
from pa.sections import Section, SectionConfigError, get_section_type


class NotFound(LookupError):
    """Raised when a named section, connection or item doesn't exist."""


class ValidationError(ValueError):
    """Raised for invalid input (bad names, out-of-range numbers, ...)."""


MAX_TEXT = 500           # max length of any free-text field
MAX_SECTIONS = 20        # keeps a daily text message to a sane size
MAX_CONNECTIONS = 500
PRIORITY_NAMES = {"high": 1, "normal": 2, "medium": 2, "low": 3}


def _clean_text(value: Any, field_name: str, required: bool = True, max_len: int = MAX_TEXT) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ValidationError(f"{field_name} is required")
        return None
    text = " ".join(str(value).split())  # collapse whitespace / newlines
    if len(text) > max_len:
        raise ValidationError(f"{field_name} is too long (max {max_len} characters)")
    return text


def slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")
    return slug[:40] or "section"


# =====================================================================
# Sections
# =====================================================================
@dataclass
class SectionRecord:
    key: str
    type: str
    title: str
    position: int
    enabled: bool
    config: dict[str, Any]

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "SectionRecord":
        return cls(
            key=row["key"],
            type=row["type"],
            title=row["title"],
            position=row["position"],
            enabled=bool(row["enabled"]),
            config=json.loads(row["config"] or "{}"),
        )

    def build(self) -> Section:
        """Instantiate the section-type class for this record."""
        return get_section_type(self.type)(self.key, self.title, self.config)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "type": self.type,
            "title": self.title,
            "position": self.position,
            "enabled": self.enabled,
            "config": self.config,
        }


def list_sections(db: Database, include_disabled: bool = True) -> list[SectionRecord]:
    sql = "SELECT * FROM sections"
    if not include_disabled:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY position, key"
    return [SectionRecord.from_row(r) for r in db.query(sql)]


def get_section(db: Database, key_or_title: str) -> SectionRecord:
    """Find a section by key, or (case-insensitively) by title."""
    row = db.query_one(
        "SELECT * FROM sections WHERE key = ? OR lower(title) = lower(?) LIMIT 1",
        (key_or_title, key_or_title),
    )
    if row is None:
        raise NotFound(f"No section called '{key_or_title}'")
    return SectionRecord.from_row(row)


def _normalize_positions(conn: sqlite3.Connection) -> None:
    """Renumber positions 10, 20, 30... so 'top'/'bottom'/moves stay simple."""
    rows = conn.execute("SELECT key FROM sections ORDER BY position, key").fetchall()
    for i, row in enumerate(rows, start=1):
        conn.execute("UPDATE sections SET position = ? WHERE key = ?", (i * 10, row["key"]))


def _resolve_position(conn: sqlite3.Connection, position: Any) -> int:
    """Turn 'top', 'bottom' or a 1-based slot number into a sort value."""
    if position is None or position == "bottom":
        row = conn.execute("SELECT COALESCE(MAX(position), 0) AS m FROM sections").fetchone()
        return row["m"] + 10
    if position == "top":
        return -1
    try:
        slot = int(position)
    except (TypeError, ValueError):
        raise ValidationError("position must be 'top', 'bottom' or a number (1 = first)")
    # Slot n goes just before the section currently at slot n.
    return max(slot, 1) * 10 - 5


def add_section(
    db: Database,
    type_name: str,
    title: str,
    config: dict[str, Any] | None = None,
    position: Any = "bottom",
    source: str = "cli",
) -> SectionRecord:
    section_cls = get_section_type(type_name)
    title = _clean_text(title, "title", max_len=60)
    clean_config = section_cls.validate_config(config or {})
    with db.transaction() as conn:
        count = conn.execute("SELECT COUNT(*) FROM sections").fetchone()[0]
        if count >= MAX_SECTIONS:
            raise ValidationError(f"You can have at most {MAX_SECTIONS} sections")
        key = base = slugify(title)
        n = 2
        while conn.execute("SELECT 1 FROM sections WHERE key = ?", (key,)).fetchone():
            key, n = f"{base}_{n}", n + 1
        conn.execute(
            "INSERT INTO sections(key, type, title, position, enabled, config) VALUES(?,?,?,?,1,?)",
            (key, type_name, title, _resolve_position(conn, position), json.dumps(clean_config)),
        )
        _normalize_positions(conn)
    db.log_change(source, "add_section", {"key": key, "type": type_name, "config_keys": sorted(clean_config)})
    return get_section(db, key)


def update_section(
    db: Database,
    key: str,
    *,
    title: str | None = None,
    enabled: bool | None = None,
    position: Any = None,
    config: dict[str, Any] | None = None,
    source: str = "cli",
) -> SectionRecord:
    record = get_section(db, key)
    section_cls = get_section_type(record.type)
    new_config = dict(record.config)
    if config:
        new_config.update(section_cls.validate_config(config))
    new_title = _clean_text(title, "title", max_len=60) if title is not None else record.title
    with db.transaction() as conn:
        new_pos = _resolve_position(conn, position) if position is not None else record.position
        conn.execute(
            "UPDATE sections SET title = ?, enabled = ?, position = ?, config = ? WHERE key = ?",
            (
                new_title,
                int(record.enabled if enabled is None else bool(enabled)),
                new_pos,
                json.dumps(new_config),
                record.key,
            ),
        )
        _normalize_positions(conn)
    db.log_change(
        source,
        "update_section",
        {
            "key": record.key,
            "type": record.type,
            "changed": sorted(
                k for k, v in {"title": title, "enabled": enabled, "position": position}.items() if v is not None
            ) + sorted(f"config.{k}" for k in (config or {})),
        },
    )
    return get_section(db, record.key)


def remove_section(db: Database, key: str, source: str = "cli") -> SectionRecord:
    record = get_section(db, key)
    with db.transaction() as conn:
        conn.execute("DELETE FROM sections WHERE key = ?", (record.key,))
        conn.execute("DELETE FROM list_items WHERE section_key = ?", (record.key,))
        _normalize_positions(conn)
    db.log_change(source, "remove_section", {"key": record.key, "type": record.type})
    return record


# =====================================================================
# List items (quotes, goals, any list-based section)
# =====================================================================
def _require_item_section(db: Database, section_key: str) -> SectionRecord:
    record = get_section(db, section_key)
    if not get_section_type(record.type).uses_items:
        raise ValidationError(f"The '{record.title}' section doesn't hold a list of items")
    return record


def add_item(
    db: Database, section_key: str, text: str, attribution: str | None = None, source: str = "cli"
) -> int:
    record = _require_item_section(db, section_key)
    text = _clean_text(text, "text")
    attribution = _clean_text(attribution, "attribution", required=False, max_len=120)
    cur = db.execute(
        "INSERT INTO list_items(section_key, text, attribution, created_at) VALUES(?,?,?,?)",
        (record.key, text, attribution, utc_now_iso()),
    )
    db.log_change(source, "add_item", {"section": record.key, "type": record.type})
    return int(cur.lastrowid)


def list_items(db: Database, section_key: str, include_inactive: bool = False) -> list[sqlite3.Row]:
    record = _require_item_section(db, section_key)
    sql = "SELECT * FROM list_items WHERE section_key = ?"
    if not include_inactive:
        sql += " AND active = 1"
    return db.query(sql + " ORDER BY id", (record.key,))


def remove_item(db: Database, section_key: str, item_id: int, source: str = "cli") -> None:
    record = _require_item_section(db, section_key)
    cur = db.execute(
        "UPDATE list_items SET active = 0 WHERE id = ? AND section_key = ? AND active = 1",
        (int(item_id), record.key),
    )
    if cur.rowcount == 0:
        raise NotFound(f"No item #{item_id} in '{record.title}'")
    db.log_change(source, "remove_item", {"section": record.key, "type": record.type})


# =====================================================================
# Networking connections
# =====================================================================
def parse_priority(value: Any) -> int:
    if isinstance(value, str) and value.strip().lower() in PRIORITY_NAMES:
        return PRIORITY_NAMES[value.strip().lower()]
    try:
        p = int(value)
    except (TypeError, ValueError):
        raise ValidationError("priority must be high, normal or low (or 1-3)")
    if p not in (1, 2, 3):
        raise ValidationError("priority must be 1 (high), 2 (normal) or 3 (low)")
    return p


def _clean_frequency(value: Any) -> int:
    try:
        days = int(value)
    except (TypeError, ValueError):
        raise ValidationError("frequency_days must be a whole number of days")
    if not 1 <= days <= 730:
        raise ValidationError("frequency_days must be between 1 and 730")
    return days


def _clean_date(value: Any, field_name: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ValidationError(f"{field_name} must be a date like 2026-01-31")


def list_connections(db: Database, include_inactive: bool = False) -> list[sqlite3.Row]:
    sql = "SELECT * FROM connections"
    if not include_inactive:
        sql += " WHERE active = 1"
    return db.query(sql + " ORDER BY name")


def get_connection(db: Database, name: str) -> sqlite3.Row:
    """Exact (case-insensitive) match first, then a unique partial match."""
    name = (name or "").strip()
    row = db.query_one("SELECT * FROM connections WHERE name = ? AND active = 1", (name,))
    if row:
        return row
    # Escape LIKE wildcards so user text is matched literally.
    pattern = "%" + name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = db.query(
        "SELECT * FROM connections WHERE active = 1 AND name LIKE ? ESCAPE '\\'", (pattern,)
    )
    if len(rows) == 1:
        return rows[0]
    if len(rows) > 1:
        names = ", ".join(r["name"] for r in rows)
        raise NotFound(f"'{name}' matches several connections: {names}")
    raise NotFound(f"No connection named '{name}'")


def add_connection(
    db: Database,
    name: str,
    contact_info: str | None = None,
    frequency_days: Any = 30,
    priority: Any = 2,
    notes: str | None = None,
    last_contacted: str | None = None,
    source: str = "cli",
) -> sqlite3.Row:
    name = _clean_text(name, "name", max_len=100)
    values = (
        name,
        _clean_text(contact_info, "contact_info", required=False, max_len=200),
        _clean_text(notes, "notes", required=False),
        _clean_frequency(frequency_days),
        parse_priority(priority),
        _clean_date(last_contacted, "last_contacted"),
        utc_now_iso(),
    )
    with db.transaction() as conn:
        if conn.execute("SELECT COUNT(*) FROM connections WHERE active = 1").fetchone()[0] >= MAX_CONNECTIONS:
            raise ValidationError(f"You can have at most {MAX_CONNECTIONS} connections")
        existing = conn.execute("SELECT id, active FROM connections WHERE name = ?", (name,)).fetchone()
        if existing and existing["active"]:
            raise ValidationError(f"A connection named '{name}' already exists")
        if existing:  # re-activate a previously removed connection
            conn.execute(
                "UPDATE connections SET contact_info=?, notes=?, frequency_days=?, priority=?, "
                "last_contacted=COALESCE(?, last_contacted), active=1 WHERE id=?",
                values[1:6] + (existing["id"],),
            )
        else:
            conn.execute(
                "INSERT INTO connections(name, contact_info, notes, frequency_days, priority, "
                "last_contacted, created_at) VALUES(?,?,?,?,?,?,?)",
                values,
            )
    db.log_change(source, "add_connection", {"has_contact_info": values[1] is not None})
    return get_connection(db, name)


def update_connection(db: Database, name: str, source: str = "cli", **fields: Any) -> sqlite3.Row:
    row = get_connection(db, name)
    cleaners = {
        "name": lambda v: _clean_text(v, "name", max_len=100),
        "contact_info": lambda v: _clean_text(v, "contact_info", required=False, max_len=200),
        "notes": lambda v: _clean_text(v, "notes", required=False),
        "frequency_days": _clean_frequency,
        "priority": parse_priority,
        "last_contacted": lambda v: _clean_date(v, "last_contacted"),
    }
    updates: dict[str, Any] = {}
    for field_name, value in fields.items():
        if value is None:
            continue
        if field_name not in cleaners:
            raise ValidationError(f"Unknown connection field '{field_name}'")
        updates[field_name] = cleaners[field_name](value)
    if not updates:
        return row
    # Column names come from the fixed `cleaners` whitelist above, never from user text.
    assignments = ", ".join(f"{col} = ?" for col in updates)
    try:
        db.execute(f"UPDATE connections SET {assignments} WHERE id = ?", (*updates.values(), row["id"]))
    except sqlite3.IntegrityError:
        raise ValidationError(f"A connection named '{updates.get('name')}' already exists")
    db.log_change(source, "update_connection", {"fields": sorted(updates)})
    return db.query_one("SELECT * FROM connections WHERE id = ?", (row["id"],))


def remove_connection(db: Database, name: str, source: str = "cli") -> sqlite3.Row:
    row = get_connection(db, name)
    db.execute("UPDATE connections SET active = 0 WHERE id = ?", (row["id"],))
    db.log_change(source, "remove_connection", {})
    return row


def mark_contacted(
    db: Database, name: str, on: date, note: str | None = None, source: str = "cli"
) -> sqlite3.Row:
    row = get_connection(db, name)
    note = _clean_text(note, "note", required=False)
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO contact_log(connection_id, contacted_on, note) VALUES(?,?,?)",
            (row["id"], on.isoformat(), note),
        )
        # Never move last_contacted backwards (e.g. logging an old contact).
        conn.execute(
            "UPDATE connections SET last_contacted = ? WHERE id = ? "
            "AND (last_contacted IS NULL OR last_contacted < ?)",
            (on.isoformat(), row["id"], on.isoformat()),
        )
    db.log_change(source, "mark_contacted", {})
    return db.query_one("SELECT * FROM connections WHERE id = ?", (row["id"],))


def latest_prompts(db: Database, section_key: str = "networking") -> list[sqlite3.Row]:
    """The numbered suggestions from the most recent reminder for a section."""
    row = db.query_one("SELECT MAX(sent_on) AS d FROM prompts WHERE section_key = ?", (section_key,))
    if not row or not row["d"]:
        return []
    return db.query(
        "SELECT * FROM prompts WHERE section_key = ? AND sent_on = ? ORDER BY item_number",
        (section_key, row["d"]),
    )


# =====================================================================
# Feature requests
# =====================================================================
def add_feature_request(db: Database, request: str, source: str = "llm") -> int:
    request = _clean_text(request, "request")
    cur = db.execute(
        "INSERT INTO feature_requests(created_at, request) VALUES(?, ?)", (utc_now_iso(), request)
    )
    db.log_change(source, "feature_request", {})
    return int(cur.lastrowid)
