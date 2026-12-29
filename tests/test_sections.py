from datetime import date

from pa import store
from pa.reminder import build_reminder, format_greeting
from pa.sections import RenderContext, Section, register_section, SECTION_TYPES
from pa.sections.builtin import NetworkingSection

from conftest import FakeLLM, TODAY


def _ctx(db, commit=False, today=TODAY, llm=None):
    return RenderContext(db=db, today=today, commit=commit, llm=llm)


def _networking(db, **config):
    store.add_section(db, "networking", "Networking", config=config or None)
    return store.get_section(db, "networking").build()


def _add(db, name, last=None, freq=30, priority=2):
    store.add_connection(db, name, frequency_days=freq, priority=priority, last_contacted=last)


# ---------------------------------------------------------------- networking
def test_networking_suggests_only_due_connections(db):
    sec = _networking(db)
    _add(db, "Due Dana", last="2026-01-01")        # 68 days ago, freq 30 -> due
    _add(db, "Recent Rae", last="2026-03-05")      # 5 days ago -> not due
    names = [row["name"] for row, _ in sec.choose(_ctx(db))]
    assert names == ["Due Dana"]


def test_never_contacted_is_due(db):
    sec = _networking(db)
    _add(db, "New Nia")
    picks = sec.choose(_ctx(db))
    assert picks[0][0]["name"] == "New Nia" and picks[0][1] is None


def test_priority_breaks_ties_and_limit_applies(db):
    sec = _networking(db, max_suggestions=2)
    _add(db, "Low Lou", last="2026-01-01", priority=3)
    _add(db, "High Hal", last="2026-01-01", priority=1)
    _add(db, "Normal Ned", last="2026-01-01", priority=2)
    names = [row["name"] for row, _ in sec.choose(_ctx(db))]
    assert names == ["High Hal", "Normal Ned"]


def test_more_overdue_ranks_higher(db):
    sec = _networking(db, max_suggestions=1)
    _add(db, "A bit late", last="2026-02-01")       # 37d / 30
    _add(db, "Very late", last="2025-10-01")        # 160d / 30
    assert sec.choose(_ctx(db))[0][0]["name"] == "Very late"


def test_commit_records_prompts_preview_does_not(db):
    sec = _networking(db)
    _add(db, "Dana")
    sec.render(_ctx(db, commit=False))
    assert store.latest_prompts(db) == []
    sec.render(_ctx(db, commit=True))
    assert len(store.latest_prompts(db)) == 1


def test_recently_suggested_moves_to_back(db):
    sec = _networking(db, max_suggestions=1)
    _add(db, "Alpha", last="2025-01-01", priority=1)  # highest score
    _add(db, "Beta", last="2026-01-01")
    yesterday = date(2026, 3, 9)
    sec.render(_ctx(db, commit=True, today=yesterday))
    assert sec.choose(_ctx(db))[0][0]["name"] == "Beta"


def test_networking_render_format(db):
    sec = _networking(db)
    store.add_connection(db, "Dana", contact_info="dana@x.com", last_contacted="2026-01-09")
    text = sec.render(_ctx(db))
    assert text.splitlines()[0] == "NETWORKING"
    assert "1. Dana (dana@x.com) - last contact 60d ago" in text
    assert "Reply DONE 1" in text


def test_networking_hidden_when_nobody_due(db):
    sec = _networking(db)
    _add(db, "Recent", last="2026-03-09")
    assert sec.render(_ctx(db)) is None


def test_networking_formatting_options(db):
    sec = _networking(db, show_contact_info=False, show_last_contact=False, reply_hint=False,
                      header_style="title", emoji=">>")
    store.add_connection(db, "Dana", contact_info="dana@x.com")
    assert sec.render(_ctx(db)) == ">> Networking\n1. Dana"


# --------------------------------------------------------------------- quote
def _quotes(db, *texts):
    store.add_section(db, "quote", "Quote")
    for t in texts:
        store.add_item(db, "quote", t, "Author")
    return store.get_section(db, "quote").build()


def test_quote_rotates_through_all_before_repeating(db):
    sec = _quotes(db, "one", "two", "three")
    seen = []
    for day in range(1, 7):
        text = sec.render(_ctx(db, commit=True, today=date(2026, 3, day)))
        seen.append(text.splitlines()[1].split('"')[1])
    assert seen == ["one", "two", "three", "one", "two", "three"]


def test_quote_preview_does_not_rotate(db):
    sec = _quotes(db, "one", "two")
    sec.render(_ctx(db))
    sec.render(_ctx(db))
    assert '"one" - Author' in sec.render(_ctx(db))


def test_quote_options(db):
    sec = _quotes(db, "one")
    sec.config.update(show_attribution=False, quote_marks=False, header_style="none")
    assert sec.render(_ctx(db)) == "one"


# ---------------------------------------------------------- list/text/generated
def test_list_all_and_numbered(db):
    store.add_section(db, "list", "Goals", config={"numbered": True})
    for g in ("Run", "Read"):
        store.add_item(db, "goals", g)
    assert store.get_section(db, "goals").build().render(_ctx(db)) == "GOALS\n1. Run\n2. Read"


def test_list_rotate(db):
    store.add_section(db, "list", "Tips", config={"mode": "rotate", "count": 1, "bullet": "*"})
    for t in ("a", "b"):
        store.add_item(db, "tips", t)
    sec = store.get_section(db, "tips").build()
    assert sec.render(_ctx(db, commit=True)).endswith("* a")
    assert sec.render(_ctx(db, commit=True, today=date(2026, 3, 11))).endswith("* b")


def test_text_section(db):
    store.add_section(db, "text", "Mantra", config={"text": "Stay curious."})
    assert store.get_section(db, "mantra").build().render(_ctx(db)) == "MANTRA\nStay curious."


def test_generated_section_avoids_recent_outputs(db):
    store.add_section(db, "generated", "Word", config={"prompt": "a word of the day"})
    sec = store.get_section(db, "word").build()
    llm = FakeLLM(snippet="Sonder")
    sec.render(_ctx(db, commit=True, llm=llm))
    llm.snippet = "Petrichor"
    sec.render(_ctx(db, commit=True, llm=llm, today=date(2026, 3, 11)))
    assert llm.calls[0]["avoid"] == [] and llm.calls[1]["avoid"] == ["Sonder"]
    for _ in range(20):
        sec.render(_ctx(db, commit=True, llm=llm))
    assert len(llm.calls[-1]["avoid"]) == sec.RECENT_LIMIT


def test_generated_section(db):
    store.add_section(db, "generated", "Word", config={"prompt": "a word of the day"})
    sec = store.get_section(db, "word").build()
    assert sec.render(_ctx(db)) is None                       # no LLM configured
    llm = FakeLLM(snippet="Sonder: the realization...")
    assert "written fresh each day" in sec.render(_ctx(db, llm=llm))  # preview: no API call
    assert sec.render(_ctx(db, commit=True, llm=llm)).endswith("Sonder: the realization...")


# ------------------------------------------------------------------ reminder
def test_greeting_placeholders():
    assert format_greeting("Hi! {weekday} {month} {day}, {year} {oops}", TODAY) == \
        "Hi! Tuesday March 10, 2026 {oops}"


def test_reminder_orders_sections_and_skips_disabled(db):
    store.add_section(db, "text", "First", config={"text": "1"})
    store.add_section(db, "text", "Second", config={"text": "2"})
    store.add_section(db, "text", "Hidden", config={"text": "x"})
    store.update_section(db, "hidden", enabled=False)
    store.update_section(db, "second", position="top")
    db.set_meta("greeting", "Hello")
    db.set_meta("signoff", "Bye")
    assert build_reminder(db, TODAY) == "Hello\n\nSECOND\n2\n\nFIRST\n1\n\nBye"


def test_broken_section_does_not_break_reminder(db):
    @register_section
    class Exploding(Section):
        type_name = "test_exploding"

        def render_body(self, ctx):
            raise RuntimeError("bug in plugin")

    try:
        store.add_section(db, "test_exploding", "Boom")
        store.add_section(db, "text", "Fine", config={"text": "ok"})
        assert "FINE\nok" in build_reminder(db, TODAY)
    finally:
        SECTION_TYPES.pop("test_exploding")


def test_empty_reminder_has_helpful_text(db):
    assert "Nothing scheduled today" in build_reminder(db, TODAY)


def test_describe_lists_common_and_specific_settings():
    desc = NetworkingSection.describe()
    assert {"header_style", "emoji", "max_suggestions"} <= set(desc["settings"])
