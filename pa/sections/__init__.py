"""
Registry of section types.

Built-in types are registered when this package is imported. Instance-
specific types can be dropped into `<data_dir>/plugins/*.py`; they are
loaded by `load_plugins()` at start-up. A plugin only needs to define a
`Section` subclass decorated with `@register_section`.
"""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path

from pa.sections.base import (  # re-exported for convenience
    COMMON_OPTIONS,
    ConfigOption,
    RenderContext,
    Section,
    SectionConfigError,
)

log = logging.getLogger(__name__)

SECTION_TYPES: dict[str, type[Section]] = {}


def register_section(cls: type[Section]) -> type[Section]:
    """Class decorator that makes a section type available to the app."""
    if not cls.type_name:
        raise ValueError(f"{cls.__name__} must set type_name")
    SECTION_TYPES[cls.type_name] = cls
    return cls


def get_section_type(type_name: str) -> type[Section]:
    try:
        return SECTION_TYPES[type_name]
    except KeyError:
        raise SectionConfigError(
            f"Unknown section type '{type_name}'. Available: {', '.join(sorted(SECTION_TYPES))}"
        ) from None


def load_plugins(plugins_dir: Path) -> list[str]:
    """Import every .py file in the plugins folder. Returns loaded names.

    Plugins are code the instance owner wrote and trusts; they are never
    created from text messages.
    """
    loaded: list[str] = []
    if not plugins_dir.is_dir():
        return loaded
    for path in sorted(plugins_dir.glob("*.py")):
        if path.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"pa_plugin_{path.stem}", path)
        if spec is None or spec.loader is None:
            continue
        try:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            loaded.append(path.stem)
        except Exception:  # a broken plugin must not take the app down
            log.exception("Failed to load plugin %s", path)
    return loaded


# Import built-in section types so they register themselves.
from pa.sections import builtin  # noqa: E402,F401

__all__ = [
    "COMMON_OPTIONS",
    "ConfigOption",
    "RenderContext",
    "SECTION_TYPES",
    "Section",
    "SectionConfigError",
    "get_section_type",
    "load_plugins",
    "register_section",
]
