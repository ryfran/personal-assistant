"""
Section types that ship with the master codebase.

  networking - prompts you to reach out to professional connections
  quote      - one quote per day from a rotating collection
  text       - a fixed note you wrote
  list       - a list of items (all of them, or a few rotating each day)
  generated  - a short piece written fresh each day by the language model
"""

from __future__ import annotations

import json
import logging
from datetime import date

from pa.sections import register_section
from pa.sections.base import ConfigOption, RenderContext, Section

log = logging.getLogger(__name__)

PRIORITY_WEIGHT = {1: 1.5, 2: 1.0, 3: 0.6}


# ---------------------------------------------------------------------------
@register_section
class NetworkingSection(Section):
    """Suggests connections whose desired contact interval has (nearly) elapsed.

    Scoring: due_ratio = days since last contact / desired frequency.
    A connection is a candidate once due_ratio >= `due_threshold`. Candidates
    are ranked by due_ratio x priority weight, so an overdue high-priority
    contact beats an overdue low-priority one. Anyone suggested within the
    last `repeat_after_days` days is moved to the back of the queue, so the
    same names don't appear every morning while others are also due.
    """

    type_name = "networking"
    description = "Prompts you to reach out to professional connections at each one's preferred frequency."
    config_options = {
        "max_suggestions": ConfigOption(int, 2, "How many people to suggest per day", minimum=1, maximum=10),
        "show_contact_info": ConfigOption(bool, True, "Show phone/email next to each name"),
        "show_last_contact": ConfigOption(bool, True, "Show how long since you last talked"),
        "due_threshold": ConfigOption(
            int, 100, "Suggest people once this % of their interval has passed", minimum=50, maximum=200
        ),
        "repeat_after_days": ConfigOption(
            int, 3, "Avoid re-suggesting the same person within this many days", minimum=0, maximum=30
        ),
        "reply_hint": ConfigOption(bool, True, "Remind me how to confirm (e.g. 'reply DONE 1')"),
    }

    @staticmethod
    def _days_since(value: str | None, today: date) -> int | None:
        if not value:
            return None
        return (today - date.fromisoformat(value[:10])).days

    def choose(self, ctx: RenderContext) -> list[tuple]:
        """Return [(row, days_since_or_None)] for today's suggestions."""
        rows = ctx.db.query("SELECT * FROM connections WHERE active = 1")
        threshold = self.config["due_threshold"] / 100
        recent = {
            r["ref_id"]
            for r in ctx.db.query(
                "SELECT ref_id FROM prompts WHERE section_key = ? AND sent_on >= ? AND sent_on < ?",
                (
                    self.key,
                    date.fromordinal(ctx.today.toordinal() - self.config["repeat_after_days"]).isoformat(),
                    ctx.today.isoformat(),
                ),
            )
        }
        scored = []
        for row in rows:
            since = self._days_since(row["last_contacted"], ctx.today)
            if since is None:
                # Never contacted: due as soon as they're added.
                ratio = max(1.0, (self._days_since(row["created_at"], ctx.today) or 0) / row["frequency_days"])
            else:
                ratio = since / row["frequency_days"]
            if ratio < threshold:
                continue
            score = ratio * PRIORITY_WEIGHT.get(row["priority"], 1.0)
            # Sort key: not-recently-suggested first, then highest score, then name.
            scored.append(((row["id"] in recent, -score, row["name"].lower()), row, since))
        scored.sort(key=lambda item: item[0])
        return [(row, since) for _, row, since in scored[: self.config["max_suggestions"]]]

    def render_body(self, ctx: RenderContext) -> list[str] | None:
        picks = self.choose(ctx)
        if not picks:
            return None
        lines = []
        for number, (row, since) in enumerate(picks, start=1):
            line = f"{number}. {row['name']}"
            if self.config["show_contact_info"] and row["contact_info"]:
                line += f" ({row['contact_info']})"
            if self.config["show_last_contact"]:
                line += " - never contacted" if since is None else f" - last contact {since}d ago"
            lines.append(line)
        if self.config["reply_hint"]:
            lines.append("Reply DONE 1 (or a name) once you've reached out.")
        if ctx.commit:
            # Remember what we suggested so "done 2" maps to the right person.
            with ctx.db.transaction() as conn:
                conn.execute(
                    "DELETE FROM prompts WHERE section_key = ? AND sent_on = ?",
                    (self.key, ctx.today.isoformat()),
                )
                conn.executemany(
                    "INSERT INTO prompts(sent_on, section_key, item_number, ref_id) VALUES(?,?,?,?)",
                    [(ctx.today.isoformat(), self.key, n, row["id"]) for n, (row, _) in enumerate(picks, 1)],
                )
        return lines


# ---------------------------------------------------------------------------
def _pick_rotating(ctx: RenderContext, section_key: str, count: int) -> list:
    """Pick the `count` least-recently-shown items; mark them shown if committing.

    Ties (e.g. never shown) are broken by id, so output is deterministic -
    which keeps previews and tests predictable.
    """
    items = ctx.db.query(
        "SELECT * FROM list_items WHERE section_key = ? AND active = 1 "
        "ORDER BY COALESCE(last_shown, '') ASC, id ASC LIMIT ?",
        (section_key, count),
    )
    if ctx.commit and items:
        with ctx.db.transaction() as conn:
            conn.executemany(
                "UPDATE list_items SET last_shown = ? WHERE id = ?",
                [(ctx.today.isoformat(), item["id"]) for item in items],
            )
    return items


@register_section
class QuoteSection(Section):
    """One quote a day, cycling through the whole collection before repeating."""

    type_name = "quote"
    description = "A quote from great literature or a leading thinker, rotating daily."
    uses_items = True
    config_options = {
        "show_attribution": ConfigOption(bool, True, "Show who said it"),
        "quote_marks": ConfigOption(bool, True, "Wrap the quote in quotation marks"),
    }

    def render_body(self, ctx: RenderContext) -> list[str] | None:
        items = _pick_rotating(ctx, self.key, 1)
        if not items:
            return None
        item = items[0]
        text = f"\"{item['text']}\"" if self.config["quote_marks"] else item["text"]
        if self.config["show_attribution"] and item["attribution"]:
            text += f" - {item['attribution']}"
        return [text]


@register_section
class TextSection(Section):
    """A fixed piece of text, e.g. a personal mantra or a standing reminder."""

    type_name = "text"
    description = "A fixed note shown every day (e.g. a mantra or standing reminder)."
    config_options = {
        "text": ConfigOption(str, "", "The text to show"),
    }

    def render_body(self, ctx: RenderContext) -> list[str] | None:
        return [self.config["text"]] if self.config["text"] else None


@register_section
class ListSection(Section):
    """A user-managed list, shown in full or a few rotating items at a time."""

    type_name = "list"
    description = "A list you manage by text (goals, habits, books...). Show all items or rotate a few daily."
    uses_items = True
    config_options = {
        "mode": ConfigOption(str, "all", "Show 'all' items or 'rotate' a few each day", choices=("all", "rotate")),
        "count": ConfigOption(int, 3, "Items per day in rotate mode", minimum=1, maximum=20),
        "numbered": ConfigOption(bool, False, "Number the items instead of using bullets"),
    }

    def render_body(self, ctx: RenderContext) -> list[str] | None:
        if self.config["mode"] == "rotate":
            items = _pick_rotating(ctx, self.key, self.config["count"])
        else:
            items = ctx.db.query(
                "SELECT * FROM list_items WHERE section_key = ? AND active = 1 ORDER BY id", (self.key,)
            )
        if not items:
            return None
        if self.config["numbered"]:
            return [f"{n}. {item['text']}" for n, item in enumerate(items, 1)]
        return [self.bullet(item["text"]) for item in items]


@register_section
class GeneratedSection(Section):
    """Text written fresh each day by the language model from a user prompt.

    Examples: "a word of the day with definition", "one interview tip".
    Skipped silently if no language model is configured or the call fails,
    so a bad day for the API never blocks the rest of the reminder.

    The last RECENT_LIMIT outputs are remembered (in the meta table) and
    passed to the model to avoid, so the same prompt doesn't produce the
    same answer every morning.
    """

    RECENT_LIMIT = 14

    type_name = "generated"
    description = "Fresh content written by the AI each day from your instructions (e.g. 'a word of the day')."
    config_options = {
        "prompt": ConfigOption(str, "", "What to write each day"),
        "max_words": ConfigOption(int, 40, "Length limit", minimum=5, maximum=150),
    }

    def render_body(self, ctx: RenderContext) -> list[str] | None:
        if not self.config["prompt"] or ctx.llm is None:
            return None
        if not ctx.commit:
            return [f"[written fresh each day: {self.config['prompt']}]"]
        meta_key = f"generated_recent:{self.key}"
        try:
            recent = json.loads(ctx.db.get_meta(meta_key, "[]") or "[]")
        except json.JSONDecodeError:
            recent = []
        try:
            text = ctx.llm.generate_snippet(
                self.config["prompt"], max_words=self.config["max_words"], today=ctx.today, avoid=recent
            )
        except Exception:
            log.exception("Generated section %s failed", self.key)
            return None
        if not text:
            return None
        ctx.db.set_meta(meta_key, json.dumps((recent + [text])[-self.RECENT_LIMIT:]))
        return [text]
