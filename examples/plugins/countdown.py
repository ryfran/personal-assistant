"""
Example instance plugin: a "countdown" section.

Copy this file into your instance's plugins folder (instance/plugins/) and
restart. You can then text: "add a countdown to my marathon on 2026-10-11".

Plugins let one instance grow features the master codebase doesn't have
yet. If a plugin proves popular (the feedback reports show which custom
section types people use), it can be promoted into pa/sections/builtin.py.
"""

from datetime import date

from pa.sections import ConfigOption, Section, register_section


@register_section
class CountdownSection(Section):
    type_name = "countdown"
    description = "Counts down the days to an event."
    config_options = {
        "event": ConfigOption(str, "", "What you're counting down to", max_length=80),
        "date": ConfigOption(str, "", "Event date, YYYY-MM-DD", max_length=10),
    }

    def render_body(self, ctx):
        try:
            target = date.fromisoformat(self.config["date"])
        except ValueError:
            return None
        days = (target - ctx.today).days
        if days < 0:
            return None
        event = self.config["event"] or "the big day"
        return [f"{event}: today!" if days == 0 else f"{days} days until {event}"]
