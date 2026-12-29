import json

from pa import feedback, store


def _populate(db):
    store.add_section(db, "networking", "Networking")
    store.add_section(db, "text", "Mantra", config={"text": "My secret mantra"})
    store.add_connection(db, "Jane Private", contact_info="jane@private.com", notes="confidential")
    store.update_section(db, "networking", config={"max_suggestions": 3}, source="llm")
    store.add_feature_request(db, "Sync with Google Calendar")


def test_report_contains_no_personal_data(db):
    _populate(db)
    report = feedback.build_report(db, include_feature_requests=False)
    dumped = json.dumps(report)
    for secret in ("Jane", "private.com", "confidential", "secret mantra", "Mantra"):
        assert secret not in dumped
    assert report["counts"]["connections"] == 1
    assert report["changed_settings"] == {"networking.config.max_suggestions": 1}
    text_section = next(s for s in report["sections"] if s["type"] == "text")
    assert text_section["config"] == {"text": "<text>"}
    assert "feature_requests" not in report


def test_report_includes_feature_requests_when_asked(db):
    _populate(db)
    assert feedback.build_report(db)["feature_requests"] == ["Sync with Google Calendar"]


def test_instance_id_is_stable(db):
    assert feedback.build_report(db)["instance_id"] == feedback.build_report(db)["instance_id"]


def test_aggregate_reports(tmp_path, db):
    _populate(db)
    feedback.write_report(db, tmp_path / "a.json")
    other = {
        "schema": feedback.REPORT_SCHEMA, "instance_id": "other", "generated_at": "2026-01-01",
        "sections": [{"type": "habit_tracker", "builtin": False, "config": {}}],
        "changed_settings": {"networking.config.max_suggestions": 2},
        "feature_requests": ["sync with  Google calendar"],
    }
    (tmp_path / "b.json").write_text(json.dumps(other))
    (tmp_path / "junk.json").write_text("not json")

    summary = feedback.aggregate_reports(feedback.load_reports(sorted(tmp_path.glob("*.json"))))
    assert summary["instances"] == 2
    assert summary["custom_section_types"] == {"habit_tracker": 1}
    assert summary["most_changed_settings"]["networking.config.max_suggestions"] == 3
    assert summary["top_feature_requests"][0] == ("sync with google calendar", 2)
