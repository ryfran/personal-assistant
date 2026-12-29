from datetime import date

import pytest

from pa import store
from pa.db import MIGRATIONS, Database
from pa.sections import SectionConfigError


# ------------------------------------------------------------------ database
def test_migrations_set_schema_version(db):
    assert db.schema_version == len(MIGRATIONS)


def test_migrate_is_idempotent(tmp_path):
    path = tmp_path / "x.db"
    Database(path).close()
    again = Database(path)  # re-opening must not re-run migrations
    assert again.schema_version == len(MIGRATIONS)
    again.close()


def test_meta_roundtrip(db):
    assert db.get_meta("k", "default") == "default"
    db.set_meta("k", "v1")
    db.set_meta("k", "v2")
    assert db.get_meta("k") == "v2"


def test_transaction_rolls_back_on_error(db):
    with pytest.raises(RuntimeError):
        with db.transaction() as conn:
            conn.execute("INSERT INTO meta(key, value) VALUES('a', '1')")
            raise RuntimeError("boom")
    assert db.get_meta("a") is None


# ------------------------------------------------------------------ sections
def titles(db):
    return [s.title for s in store.list_sections(db)]


def test_add_sections_positions(db):
    store.add_section(db, "text", "B")
    store.add_section(db, "text", "C", position="bottom")
    store.add_section(db, "text", "A", position="top")
    store.add_section(db, "text", "Between", position=2)
    assert titles(db) == ["A", "Between", "B", "C"]
    assert [s.position for s in store.list_sections(db)] == [10, 20, 30, 40]


def test_section_keys_are_unique(db):
    a = store.add_section(db, "text", "Notes")
    b = store.add_section(db, "text", "Notes")
    assert a.key == "notes" and b.key == "notes_2"


def test_unknown_section_type_rejected(db):
    with pytest.raises(SectionConfigError):
        store.add_section(db, "nope", "X")


def test_update_section_validates_config(db):
    store.add_section(db, "networking", "Networking")
    rec = store.update_section(db, "networking", config={"max_suggestions": "3", "emoji": "*"})
    assert rec.config["max_suggestions"] == 3
    with pytest.raises(SectionConfigError):
        store.update_section(db, "networking", config={"max_suggestions": 99})
    with pytest.raises(SectionConfigError):
        store.update_section(db, "networking", config={"not_a_setting": 1})
    with pytest.raises(SectionConfigError):
        store.update_section(db, "networking", config={"header_style": "sparkly"})


def test_update_section_move_and_disable(db):
    store.add_section(db, "text", "A")
    store.add_section(db, "text", "B")
    store.update_section(db, "B", position="top", enabled=False)
    sections = store.list_sections(db)
    assert [s.title for s in sections] == ["B", "A"]
    assert sections[0].enabled is False
    assert [s.title for s in store.list_sections(db, include_disabled=False)] == ["A"]


def test_find_section_by_title_case_insensitive(db):
    store.add_section(db, "quote", "Quote of the Day")
    assert store.get_section(db, "quote of the day").key == "quote_of_the_day"
    with pytest.raises(store.NotFound):
        store.get_section(db, "missing")


def test_remove_section_deletes_items(db):
    store.add_section(db, "list", "Goals")
    store.add_item(db, "goals", "Run 5k")
    store.remove_section(db, "goals")
    assert db.query("SELECT * FROM list_items") == []


def test_section_limit(db):
    for i in range(store.MAX_SECTIONS):
        store.add_section(db, "text", f"S{i}")
    with pytest.raises(store.ValidationError):
        store.add_section(db, "text", "one too many")


def test_title_validation(db):
    with pytest.raises(store.ValidationError):
        store.add_section(db, "text", "   ")
    with pytest.raises(store.ValidationError):
        store.add_section(db, "text", "x" * 61)


# --------------------------------------------------------------------- items
def test_items_only_on_list_sections(db):
    store.add_section(db, "text", "Note")
    with pytest.raises(store.ValidationError):
        store.add_item(db, "note", "nope")


def test_add_and_remove_item(db):
    store.add_section(db, "list", "Goals")
    item_id = store.add_item(db, "Goals", "  Read   more \n books ")
    assert [r["text"] for r in store.list_items(db, "goals")] == ["Read more books"]
    store.remove_item(db, "goals", item_id)
    assert store.list_items(db, "goals") == []
    with pytest.raises(store.NotFound):
        store.remove_item(db, "goals", item_id)


# --------------------------------------------------------------- connections
def test_connection_crud(db):
    row = store.add_connection(db, "Jane Smith", contact_info="jane@x.com", frequency_days=14, priority="high")
    assert row["priority"] == 1 and row["frequency_days"] == 14
    store.update_connection(db, "jane smith", notes="met at conf", frequency_days=21)
    row = store.get_connection(db, "Jane Smith")
    assert row["notes"] == "met at conf" and row["frequency_days"] == 21
    store.remove_connection(db, "Jane")
    with pytest.raises(store.NotFound):
        store.get_connection(db, "Jane Smith")


def test_duplicate_connection_rejected(db):
    store.add_connection(db, "Jane Smith")
    with pytest.raises(store.ValidationError):
        store.add_connection(db, "jane smith")


def test_readding_removed_connection_reactivates(db):
    store.add_connection(db, "Jane Smith")
    store.remove_connection(db, "Jane Smith")
    store.add_connection(db, "Jane Smith", frequency_days=60)
    assert store.get_connection(db, "Jane Smith")["frequency_days"] == 60


def test_partial_match_and_ambiguity(db):
    store.add_connection(db, "Jane Smith")
    store.add_connection(db, "Jane Doe")
    store.add_connection(db, "Bob Lee")
    assert store.get_connection(db, "bob")["name"] == "Bob Lee"
    with pytest.raises(store.NotFound, match="several"):
        store.get_connection(db, "Jane")


def test_like_wildcards_are_literal(db):
    store.add_connection(db, "Jane Smith")
    with pytest.raises(store.NotFound):
        store.get_connection(db, "%")
    with pytest.raises(store.NotFound):
        store.get_connection(db, "_")


@pytest.mark.parametrize("field,value", [
    ("frequency_days", 0), ("frequency_days", "abc"), ("priority", 7),
    ("priority", "urgent"), ("last_contacted", "yesterday"),
])
def test_connection_validation(db, field, value):
    with pytest.raises(store.ValidationError):
        store.add_connection(db, "X", **{field: value})


def test_update_rejects_unknown_field(db):
    store.add_connection(db, "Jane")
    with pytest.raises(store.ValidationError):
        store.update_connection(db, "Jane", active=0)


def test_mark_contacted_never_moves_backwards(db):
    store.add_connection(db, "Jane")
    store.mark_contacted(db, "Jane", date(2026, 3, 1))
    store.mark_contacted(db, "Jane", date(2026, 2, 1), note="old call")
    assert store.get_connection(db, "Jane")["last_contacted"] == "2026-03-01"
    assert len(db.query("SELECT * FROM contact_log")) == 2


def test_changes_are_logged(db):
    store.add_connection(db, "Jane", source="llm")
    row = db.query_one("SELECT * FROM change_log ORDER BY id DESC")
    assert row["source"] == "llm" and row["action"] == "add_connection"
    assert "Jane" not in row["detail"]  # no personal data in the change log
