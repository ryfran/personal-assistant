"""
The Section framework: the building block of the daily reminder.

A *section type* is a Python class (e.g. NetworkingSection). A *section* is
a row in the `sections` table that says "show a section of this type, with
this title, at this position, with these settings". The user can have
several sections of the same type (e.g. two "list" sections: Goals and
Books to read).

To add a new kind of section - in the master codebase or in an instance's
`plugins/` folder - subclass `Section`, describe its settings in
`config_options`, implement `render_body`, and decorate it with
`@register_section`. Nothing else needs to change: the reminder builder,
the text-command parser and the language-model tools all discover it
through the registry.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:  # imported only for type hints, avoids import cycles
    from pa.db import Database
    from pa.llm import LLMClient


class SectionConfigError(ValueError):
    """Raised when a section setting is unknown or has an invalid value."""


@dataclass(frozen=True)
class ConfigOption:
    """Describes one user-adjustable setting of a section type."""

    kind: type                      # str, int or bool
    default: Any
    description: str
    choices: tuple | None = None    # allowed values, if restricted
    minimum: int | None = None
    maximum: int | None = None
    max_length: int = 500           # for strings

    def coerce(self, name: str, value: Any) -> Any:
        """Validate and convert a proposed value, or raise SectionConfigError."""
        if self.kind is bool:
            if isinstance(value, str):
                value = value.strip().lower() in ("1", "true", "yes", "on")
            value = bool(value)
        elif self.kind is int:
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise SectionConfigError(f"'{name}' must be a whole number")
            if self.minimum is not None and value < self.minimum:
                raise SectionConfigError(f"'{name}' must be at least {self.minimum}")
            if self.maximum is not None and value > self.maximum:
                raise SectionConfigError(f"'{name}' must be at most {self.maximum}")
        else:
            value = str(value)
            if len(value) > self.max_length:
                raise SectionConfigError(f"'{name}' is too long (max {self.max_length} chars)")
        if self.choices is not None and value not in self.choices:
            raise SectionConfigError(f"'{name}' must be one of: {', '.join(map(str, self.choices))}")
        return value


# Formatting settings every section supports, regardless of type.
COMMON_OPTIONS: dict[str, ConfigOption] = {
    "header_style": ConfigOption(
        str, "upper", "How the section title is shown",
        choices=("upper", "title", "plain", "none"),
    ),
    "emoji": ConfigOption(str, "", "Emoji or symbol shown before the title", max_length=8),
    "bullet": ConfigOption(str, "-", "Bullet symbol for list items", max_length=4),
}


@dataclass
class RenderContext:
    """Everything a section may need while rendering."""

    db: "Database"
    today: date
    commit: bool = False            # True only when the reminder is really sent
    llm: "LLMClient | None" = None
    extras: dict[str, Any] = field(default_factory=dict)


class Section:
    """Base class for all section types."""

    type_name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    # Type-specific settings (in addition to COMMON_OPTIONS).
    config_options: ClassVar[dict[str, ConfigOption]] = {}
    # True if the section stores its content as rows in `list_items`.
    uses_items: ClassVar[bool] = False

    def __init__(self, key: str, title: str, config: dict[str, Any] | None = None):
        self.key = key
        self.title = title
        # Start from defaults, then overlay stored settings.
        self.config = {name: opt.default for name, opt in self.all_options().items()}
        self.config.update(config or {})

    # ----------------------------------------------------------- settings
    @classmethod
    def all_options(cls) -> dict[str, ConfigOption]:
        return {**COMMON_OPTIONS, **cls.config_options}

    @classmethod
    def validate_config(cls, changes: dict[str, Any]) -> dict[str, Any]:
        """Return a cleaned copy of `changes`, rejecting unknown/invalid keys."""
        options = cls.all_options()
        clean: dict[str, Any] = {}
        for name, value in changes.items():
            if name not in options:
                raise SectionConfigError(
                    f"Unknown setting '{name}' for {cls.type_name} sections. "
                    f"Valid settings: {', '.join(sorted(options))}"
                )
            clean[name] = options[name].coerce(name, value)
        return clean

    @classmethod
    def describe(cls) -> dict[str, Any]:
        """A JSON-friendly description, used by the LLM tools and 'help'."""
        return {
            "type": cls.type_name,
            "description": cls.description,
            "uses_items": cls.uses_items,
            "settings": {
                name: {
                    "type": opt.kind.__name__,
                    "default": opt.default,
                    "description": opt.description,
                    **({"choices": list(opt.choices)} if opt.choices else {}),
                }
                for name, opt in cls.all_options().items()
            },
        }

    # ---------------------------------------------------------- rendering
    def render_body(self, ctx: RenderContext) -> list[str] | None:
        """Return the section's lines, or None to leave it out today."""
        raise NotImplementedError

    def bullet(self, text: str) -> str:
        b = self.config.get("bullet", "-")
        return f"{b} {text}" if b else text

    def header(self) -> str | None:
        style = self.config.get("header_style", "upper")
        if style == "none":
            return None
        title = {
            "upper": self.title.upper(),
            "title": self.title.title(),
        }.get(style, self.title)
        emoji = self.config.get("emoji", "")
        return f"{emoji} {title}".strip()

    def render(self, ctx: RenderContext) -> str | None:
        body = self.render_body(ctx)
        if not body:
            return None
        head = self.header()
        return "\n".join(([head] if head else []) + body)
