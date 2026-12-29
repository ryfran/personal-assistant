from pa import commands, store
from pa.reminder import build_reminder

from conftest import TODAY


def run(db, text, llm=False):
    return commands.try_handle(db, text, TODAY, llm_available=llm)


def test_help_starts_with_registered_line(db):
    from pa.consent import HELP_COMPLIANCE

    for text in ("help", "HELP", "Info", "?"):
        assert run(db, text).startswith(HELP_COMPLIANCE + "\n")
    assert run(db, "help", llm=True) == HELP_COMPLIANCE + "\n" + commands.HELP_COMMANDS_LLM
    assert "ADD Name" in run(db, "help")


def test_commands_gives_details(db):
    assert "DONE 1 (or DONE Jane Smith)" in run(db, "commands")
    assert "ADD Jane Smith" in run(db, "COMMANDS")
    assert "Or just ask" in run(db, "commands", llm=True)


def test_unknown_text_returns_none(db):
    assert run(db, "what's the weather") is None


def test_done_by_number_uses_last_reminder(db):
    store.add_section(db, "networking", "Networking")
    store.add_connection(db, "Ana", priority="high")
    store.add_connection(db, "Ben")
    build_reminder(db, TODAY, commit=True)
    reply = run(db, "Done 1 and 2")
    assert reply == "Nice work! Logged contact with Ana, Ben."
    assert store.get_connection(db, "Ana")["last_contacted"] == TODAY.isoformat()


def test_done_number_out_of_range(db):
    store.add_section(db, "networking", "Networking")
    store.add_connection(db, "Ana")
    build_reminder(db, TODAY, commit=True)
    assert "no #5" in run(db, "done 5")


def test_done_number_before_any_reminder(db):
    assert "haven't suggested" in run(db, "done 1")


def test_done_by_name(db):
    store.add_connection(db, "Jane Smith")
    assert "Jane Smith" in run(db, "contacted jane")


def test_done_unknown_name(db):
    store.add_connection(db, "Jane Smith")
    assert "No connection" in run(db, "done Zed")
    # With an AI available, unclear text is passed on to the agent instead.
    assert run(db, "done talking to the recruiter", llm=True) is None


def test_add_connection_parsing(db):
    reply = run(db, "ADD Jane Smith, jane@x.com, every 2 weeks, high priority, met at PyCon")
    assert reply == "Added Jane Smith - I'll nudge you every 14 days."
    row = store.get_connection(db, "Jane Smith")
    assert (row["contact_info"], row["priority"], row["notes"]) == ("jane@x.com", 1, "met at PyCon")


def test_add_named_frequency_and_phone(db):
    run(db, "add Bob, +1 206 555 0100, quarterly")
    row = store.get_connection(db, "Bob")
    assert row["frequency_days"] == 91 and row["contact_info"] == "+1 206 555 0100"


def test_add_and_remove_deferred_to_agent_when_llm_available(db):
    assert run(db, "add a quote section at the bottom", llm=True) is None
    assert run(db, "remove the quote", llm=True) is None


def test_remove(db):
    store.add_connection(db, "Jane Smith")
    assert run(db, "remove Jane Smith") == "Removed Jane Smith."
    assert "No connection" in run(db, "remove Jane Smith")


def test_connections_listing(db):
    assert "No connections yet" in run(db, "connections")
    store.add_connection(db, "Ana", last_contacted="2026-03-01", frequency_days=30)
    store.add_connection(db, "Ben")
    out = run(db, "connections")
    assert "Ana - every 30d, due in 21d" in out
    assert "Ben - every 30d, never contacted" in out


def test_sections_listing(db):
    store.add_section(db, "text", "Note")
    store.update_section(db, "note", enabled=False)
    assert run(db, "sections") == "1. Note (text) - off"


def test_pause_resume(db):
    run(db, "pause")
    assert db.get_meta("paused") == "1"
    run(db, "Resume!")
    assert db.get_meta("paused") == "0"


def test_preview_has_no_side_effects(db):
    store.add_section(db, "networking", "Networking")
    store.add_connection(db, "Ana")
    assert "Ana" in run(db, "preview")
    assert store.latest_prompts(db) == []
