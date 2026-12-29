import shutil
from pathlib import Path

from pa import store
from pa.reminder import build_reminder
from pa.sections import SECTION_TYPES, load_plugins

from conftest import TODAY

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "plugins" / "countdown.py"


def test_example_plugin_loads_and_renders(tmp_path, db):
    shutil.copy(EXAMPLE, tmp_path / "countdown.py")
    try:
        assert load_plugins(tmp_path) == ["countdown"]
        store.add_section(db, "countdown", "Marathon",
                          config={"event": "the marathon", "date": "2026-03-20"})
        assert "10 days until the marathon" in build_reminder(db, TODAY)
    finally:
        SECTION_TYPES.pop("countdown", None)


def test_broken_plugin_is_skipped(tmp_path):
    (tmp_path / "broken.py").write_text("raise RuntimeError('bad plugin')")
    (tmp_path / "_private.py").write_text("raise RuntimeError('should not load')")
    assert load_plugins(tmp_path) == []


def test_missing_plugin_dir(tmp_path):
    assert load_plugins(tmp_path / "nope") == []
