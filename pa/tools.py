"""
The tools the language model may use to read and change the assistant.

This list is the *entire* surface the model can touch: it cannot run code,
read files or reach the network. Every tool goes through `pa.store`, which
validates input and records each change in the change log.

To expose a new capability to the agent, write a handler and add a `Tool`
to `TOOLS`. Keep the list order stable - it is part of the cached prompt.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pa import store
from pa.config import TIME_RE
from pa.db import Database
from pa.reminder import GREETING_FIELDS, build_reminder
from pa.sections import SECTION_TYPES, SectionConfigError

SOURCE = "llm"


@dataclass
class ToolContext:
    db: Database
    today: date
    llm: Any = None
    # Human-readable summary of every change made while handling one text.
    changes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict
    handler: Callable[[ToolContext, dict], Any]

    def to_api(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema}


def _obj(properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "object",
        "properties": properties or {},
        "required": required or [],
        "additionalProperties": False,
    }


def _row(row) -> dict:
    return {k: row[k] for k in row.keys()}


def _connection_view(row) -> dict:
    data = _row(row)
    data["priority"] = {1: "high", 2: "normal", 3: "low"}.get(data["priority"], data["priority"])
    data.pop("active", None)
    return data


# --------------------------------------------------------------------- handlers
def _list_section_types(ctx: ToolContext, args: dict) -> Any:
    return [cls.describe() for _, cls in sorted(SECTION_TYPES.items())]


def _list_sections(ctx: ToolContext, args: dict) -> Any:
    return [r.to_dict() for r in store.list_sections(ctx.db)]


def _add_section(ctx: ToolContext, args: dict) -> Any:
    rec = store.add_section(
        ctx.db, args["type"], args["title"], args.get("config"), args.get("position", "bottom"), source=SOURCE
    )
    ctx.changes.append(f"added section '{rec.title}'")
    return rec.to_dict()


def _update_section(ctx: ToolContext, args: dict) -> Any:
    rec = store.update_section(
        ctx.db,
        args["section"],
        title=args.get("title"),
        enabled=args.get("enabled"),
        position=args.get("position"),
        config=args.get("config"),
        source=SOURCE,
    )
    ctx.changes.append(f"updated section '{rec.title}'")
    return rec.to_dict()


def _remove_section(ctx: ToolContext, args: dict) -> Any:
    rec = store.remove_section(ctx.db, args["section"], source=SOURCE)
    ctx.changes.append(f"removed section '{rec.title}'")
    return {"removed": rec.key}


def _list_items(ctx: ToolContext, args: dict) -> Any:
    return [
        {"id": r["id"], "text": r["text"], "attribution": r["attribution"], "last_shown": r["last_shown"]}
        for r in store.list_items(ctx.db, args["section"])
    ]


def _add_item(ctx: ToolContext, args: dict) -> Any:
    item_id = store.add_item(ctx.db, args["section"], args["text"], args.get("attribution"), source=SOURCE)
    ctx.changes.append(f"added an item to '{args['section']}'")
    return {"id": item_id}


def _remove_item(ctx: ToolContext, args: dict) -> Any:
    store.remove_item(ctx.db, args["section"], args["item_id"], source=SOURCE)
    ctx.changes.append(f"removed item #{args['item_id']} from '{args['section']}'")
    return {"removed": args["item_id"]}


def _list_connections(ctx: ToolContext, args: dict) -> Any:
    return [_connection_view(r) for r in store.list_connections(ctx.db)]


def _add_connection(ctx: ToolContext, args: dict) -> Any:
    row = store.add_connection(
        ctx.db,
        args["name"],
        contact_info=args.get("contact_info"),
        frequency_days=args.get("frequency_days", 30),
        priority=args.get("priority", "normal"),
        notes=args.get("notes"),
        last_contacted=args.get("last_contacted"),
        source=SOURCE,
    )
    ctx.changes.append(f"added connection {row['name']}")
    return _connection_view(row)


def _update_connection(ctx: ToolContext, args: dict) -> Any:
    fields = {k: v for k, v in args.items() if k != "name"}
    if "new_name" in fields:
        fields["name"] = fields.pop("new_name")
    row = store.update_connection(ctx.db, args["name"], source=SOURCE, **fields)
    ctx.changes.append(f"updated connection {row['name']}")
    return _connection_view(row)


def _remove_connection(ctx: ToolContext, args: dict) -> Any:
    row = store.remove_connection(ctx.db, args["name"], source=SOURCE)
    ctx.changes.append(f"removed connection {row['name']}")
    return {"removed": row["name"]}


def _mark_contacted(ctx: ToolContext, args: dict) -> Any:
    on = date.fromisoformat(args["date"]) if args.get("date") else ctx.today
    if on > ctx.today:
        raise store.ValidationError("date can't be in the future")
    row = store.mark_contacted(ctx.db, args["name"], on, args.get("note"), source=SOURCE)
    ctx.changes.append(f"logged contact with {row['name']}")
    return _connection_view(row)


def _contact_history(ctx: ToolContext, args: dict) -> Any:
    row = store.get_connection(ctx.db, args["name"])
    log = ctx.db.query(
        "SELECT contacted_on, note FROM contact_log WHERE connection_id = ? ORDER BY contacted_on DESC LIMIT 20",
        (row["id"],),
    )
    return {"connection": _connection_view(row), "history": [_row(r) for r in log]}


def _get_settings(ctx: ToolContext, args: dict) -> Any:
    db = ctx.db
    return {
        "send_time": db.get_meta("send_time"),
        "timezone": db.get_meta("timezone"),
        "greeting": db.get_meta("greeting"),
        "signoff": db.get_meta("signoff", ""),
        "paused": db.get_meta("paused", "0") == "1",
        "greeting_placeholders": [f"{{{f}}}" for f in GREETING_FIELDS],
    }


def _update_settings(ctx: ToolContext, args: dict) -> Any:
    db = ctx.db
    if "send_time" in args:
        if not TIME_RE.match(args["send_time"]):
            raise store.ValidationError("send_time must be HH:MM in 24-hour time, e.g. 07:30")
    if "timezone" in args:
        try:
            ZoneInfo(args["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            raise store.ValidationError("timezone must be an IANA name like America/New_York")
    for key in ("greeting", "signoff"):
        if key in args and len(args[key]) > 200:
            raise store.ValidationError(f"{key} is too long (max 200 characters)")
    for key in ("send_time", "timezone", "greeting", "signoff"):
        if key in args:
            db.set_meta(key, args[key])
            ctx.changes.append(f"set {key}")
    if "paused" in args:
        db.set_meta("paused", "1" if args["paused"] else "0")
        ctx.changes.append("paused daily messages" if args["paused"] else "resumed daily messages")
    db.log_change(SOURCE, "update_settings", {"fields": sorted(args)})
    return _get_settings(ctx, {})


def _preview_reminder(ctx: ToolContext, args: dict) -> Any:
    return {"preview": build_reminder(ctx.db, ctx.today, commit=False, llm=ctx.llm)}


def _record_feature_request(ctx: ToolContext, args: dict) -> Any:
    req_id = store.add_feature_request(ctx.db, args["request"], source=SOURCE)
    ctx.changes.append("logged a feature request")
    return {"id": req_id, "status": "logged for the developers"}


# ------------------------------------------------------------------ definitions
_SECTION = {"type": "string", "description": "Section key or title, e.g. 'networking' or 'Quote'"}
_POSITION = {
    "type": ["string", "integer"],
    "description": "'top', 'bottom', or a 1-based slot number (1 = first section)",
}
_CONFIG = {
    "type": "object",
    "description": "Settings to change. Valid keys depend on the section type - see list_section_types.",
}
_PRIORITY = {"type": "string", "enum": ["high", "normal", "low"]}

TOOLS: list[Tool] = [
    Tool("list_section_types", "List the kinds of sections that can be added, with their settings.",
         _obj(), _list_section_types),
    Tool("list_sections", "List the sections of the daily message in order, with their settings.",
         _obj(), _list_sections),
    Tool("add_section", "Add a new section to the daily message.",
         _obj({"type": {"type": "string", "description": "Section type, from list_section_types"},
               "title": {"type": "string"}, "position": _POSITION, "config": _CONFIG},
              ["type", "title"]), _add_section),
    Tool("update_section",
         "Change a section: rename it, enable/disable it, move it, or change its formatting/settings.",
         _obj({"section": _SECTION, "title": {"type": "string"}, "enabled": {"type": "boolean"},
               "position": _POSITION, "config": _CONFIG}, ["section"]), _update_section),
    Tool("remove_section", "Delete a section and its stored items. Prefer update_section enabled=false "
         "if the user might want it back.", _obj({"section": _SECTION}, ["section"]), _remove_section),
    Tool("list_items", "List the stored items of a list-based section (quote, list).",
         _obj({"section": _SECTION}, ["section"]), _list_items),
    Tool("add_item", "Add an item (e.g. a quote, a goal) to a list-based section.",
         _obj({"section": _SECTION, "text": {"type": "string"},
               "attribution": {"type": "string", "description": "Author/source, for quotes"}},
              ["section", "text"]), _add_item),
    Tool("remove_item", "Remove an item from a list-based section by its id (from list_items).",
         _obj({"section": _SECTION, "item_id": {"type": "integer"}}, ["section", "item_id"]), _remove_item),
    Tool("list_connections", "List professional-networking connections.", _obj(), _list_connections),
    Tool("add_connection", "Add a professional connection to keep in touch with.",
         _obj({"name": {"type": "string"},
               "contact_info": {"type": "string", "description": "Phone, email, LinkedIn... (optional)"},
               "frequency_days": {"type": "integer", "description": "Desired days between contacts (default 30)"},
               "priority": _PRIORITY, "notes": {"type": "string"},
               "last_contacted": {"type": "string", "description": "YYYY-MM-DD, if known"}},
              ["name"]), _add_connection),
    Tool("update_connection", "Change a connection's details.",
         _obj({"name": {"type": "string", "description": "Current name"},
               "new_name": {"type": "string"}, "contact_info": {"type": "string"},
               "frequency_days": {"type": "integer"}, "priority": _PRIORITY, "notes": {"type": "string"},
               "last_contacted": {"type": "string", "description": "YYYY-MM-DD"}},
              ["name"]), _update_connection),
    Tool("remove_connection", "Stop tracking a connection.",
         _obj({"name": {"type": "string"}}, ["name"]), _remove_connection),
    Tool("mark_contacted", "Record that the user reached out to a connection.",
         _obj({"name": {"type": "string"},
               "date": {"type": "string", "description": "YYYY-MM-DD; defaults to today"},
               "note": {"type": "string"}}, ["name"]), _mark_contacted),
    Tool("contact_history", "Show a connection's details and recent contact history.",
         _obj({"name": {"type": "string"}}, ["name"]), _contact_history),
    Tool("get_settings", "Show delivery time, time zone, greeting, sign-off and pause state.",
         _obj(), _get_settings),
    Tool("update_settings", "Change delivery time, time zone, greeting/sign-off text, or pause/resume "
         "the daily message.",
         _obj({"send_time": {"type": "string", "description": "HH:MM, 24-hour"},
               "timezone": {"type": "string", "description": "IANA name, e.g. America/Chicago"},
               "greeting": {"type": "string", "description": "First line; may use {weekday} {month} {day} {year}"},
               "signoff": {"type": "string", "description": "Last line; empty string for none"},
               "paused": {"type": "boolean"}}), _update_settings),
    Tool("preview_reminder", "Show what today's daily message looks like with the current setup.",
         _obj(), _preview_reminder),
    Tool("record_feature_request",
         "Log something the user wants that no tool can do yet, so developers can build it.",
         _obj({"request": {"type": "string", "description": "Concise description of the wanted feature"}},
              ["request"]), _record_feature_request),
]

TOOLS_BY_NAME = {t.name: t for t in TOOLS}


def api_tool_definitions() -> list[dict]:
    return [t.to_api() for t in TOOLS]


def run_tool(ctx: ToolContext, name: str, args: dict) -> tuple[str, bool]:
    """Execute a tool call. Returns (result_text, is_error).

    Expected problems (bad input, unknown names) come back as error results
    the model can read and correct; they never crash the app.
    """
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        return f"Unknown tool '{name}'", True
    if not isinstance(args, dict):
        return "Tool input must be an object", True
    try:
        result = tool.handler(ctx, args)
    except KeyError as exc:
        return f"Missing required field: {exc.args[0]}", True
    except (store.NotFound, store.ValidationError, SectionConfigError, ValueError) as exc:
        return str(exc), True
    return json.dumps(result, default=str), False
