"""
Feedback loop between instances ("forks") and the master codebase.

Instance side - `build_report()`:
    Produces an anonymised JSON summary of how this instance is customised:
    which section types are used, which settings were changed and to what
    (only for settings with fixed choices, numbers or yes/no - never free
    text), how often each kind of change happens, and the feature requests
    the user made that the app couldn't fulfil. No names, contact details,
    quotes, notes or message text are included, except feature-request text,
    which is included only on request and should be reviewed before sharing.
    The owner reviews the file and submits it (e.g. attached to a GitHub
    issue or pull request) - nothing is sent automatically.

Master side - `aggregate_reports()`:
    Combines many reports into a ranked summary that tells maintainers what
    to improve: popular custom section types (candidates to promote into
    the master codebase), settings people change most often (candidates for
    better defaults), and the most common feature requests.
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

from pa import __version__
from pa.db import Database, utc_now_iso
from pa.sections import SECTION_TYPES
from pa.sections import builtin as _builtin_module

REPORT_SCHEMA = "pa-feedback/1"
BUILTIN_TYPES = {
    cls.type_name
    for cls in vars(_builtin_module).values()
    if isinstance(cls, type) and getattr(cls, "type_name", "") and cls.__module__ == _builtin_module.__name__
}


def _instance_id(db: Database) -> str:
    """A random id so reports from one instance can be de-duplicated. Not
    derived from anything personal."""
    value = db.get_meta("instance_id")
    if not value:
        value = uuid.uuid4().hex
        db.set_meta("instance_id", value)
    return value


def _safe_config(type_name: str, config: dict[str, Any]) -> dict[str, Any]:
    """Keep only setting values that can't contain personal text."""
    cls = SECTION_TYPES.get(type_name)
    options = cls.all_options() if cls else {}
    safe: dict[str, Any] = {}
    for key, value in config.items():
        opt = options.get(key)
        if opt and (opt.choices or opt.kind in (bool, int)):
            safe[key] = value
        else:
            safe[key] = "<text>"  # record that it's set, not what it says
    return safe


def build_report(db: Database, include_feature_requests: bool = True) -> dict[str, Any]:
    sections = db.query("SELECT type, position, enabled, config FROM sections ORDER BY position")
    actions = Counter()
    changed_settings = Counter()
    for row in db.query("SELECT source, action, detail FROM change_log WHERE source != 'seed'"):
        actions[f"{row['source']}:{row['action']}"] += 1
        detail = json.loads(row["detail"] or "{}")
        if row["action"] == "update_section":
            for field in detail.get("changed", []):
                changed_settings[f"{detail.get('type', '?')}.{field}"] += 1
        elif row["action"] == "update_settings":
            for field in detail.get("fields", []):
                changed_settings[f"settings.{field}"] += 1

    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "app_version": __version__,
        "db_schema_version": db.schema_version,
        "instance_id": _instance_id(db),
        "generated_at": utc_now_iso(),
        "sections": [
            {
                "type": s["type"],
                "enabled": bool(s["enabled"]),
                "builtin": s["type"] in BUILTIN_TYPES,
                "config": _safe_config(s["type"], json.loads(s["config"] or "{}")),
            }
            for s in sections
        ],
        "counts": {
            "connections": db.query_one("SELECT COUNT(*) AS n FROM connections WHERE active = 1")["n"],
            "contacts_logged": db.query_one("SELECT COUNT(*) AS n FROM contact_log")["n"],
            "texts_in": db.query_one("SELECT COUNT(*) AS n FROM messages WHERE direction='in'")["n"],
            "reminders_sent": db.query_one("SELECT COUNT(*) AS n FROM messages WHERE kind='reminder'")["n"],
        },
        "change_actions": dict(sorted(actions.items())),
        "changed_settings": dict(sorted(changed_settings.items())),
    }
    if include_feature_requests:
        report["feature_requests"] = [
            r["request"] for r in db.query("SELECT request FROM feature_requests ORDER BY id")
        ]
    return report


def write_report(db: Database, path: Path, include_feature_requests: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(build_report(db, include_feature_requests), indent=2), encoding="utf-8")
    return path


# ------------------------------------------------------------ master side
def load_reports(paths: Iterable[Path]) -> list[dict[str, Any]]:
    """Load report files, skipping anything malformed. Keeps the newest
    report per instance."""
    latest: dict[str, dict[str, Any]] = {}
    for path in paths:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict) or data.get("schema") != REPORT_SCHEMA:
            continue
        key = str(data.get("instance_id", path))
        if key not in latest or data.get("generated_at", "") > latest[key].get("generated_at", ""):
            latest[key] = data
    return list(latest.values())


def aggregate_reports(reports: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(reports)
    type_usage = Counter()
    custom_types = Counter()
    setting_values: dict[str, Counter] = {}
    changed = Counter()
    requests = Counter()
    for r in reports:
        seen_types = set()
        for s in r.get("sections", []):
            seen_types.add(s.get("type"))
            if not s.get("builtin", True):
                custom_types[s.get("type")] += 1
            for key, value in (s.get("config") or {}).items():
                if value != "<text>":
                    setting_values.setdefault(f"{s.get('type')}.{key}", Counter())[json.dumps(value)] += 1
        type_usage.update(t for t in seen_types if t)
        changed.update(r.get("changed_settings", {}))
        requests.update(
            " ".join(str(q).lower().split()) for q in r.get("feature_requests", []) if str(q).strip()
        )
    return {
        "instances": n,
        "section_type_usage": {t: f"{c}/{n}" for t, c in type_usage.most_common()},
        "custom_section_types": dict(custom_types.most_common()),
        "most_changed_settings": dict(changed.most_common(20)),
        "popular_setting_values": {
            k: dict(v.most_common(3)) for k, v in sorted(setting_values.items())
        },
        "top_feature_requests": requests.most_common(25),
    }
