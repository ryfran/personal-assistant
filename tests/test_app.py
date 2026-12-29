from datetime import date, datetime
from unittest.mock import patch

import pytest

from pa import store
from pa.app import RATE_LIMIT_REPLY, Assistant
from pa.channels import ConsoleChannel, TwilioChannel, split_message
from pa.config import ConfigError, Settings
from pa.scheduler import ReminderScheduler
from pa.security import (
    is_owner, normalize_phone, sanitize_inbound, twilio_signature, verify_twilio_signature,
)
from pa.server import create_app

from conftest import OWNER, TODAY, FakeLLM, response, text_block


@pytest.fixture(autouse=True)
def _owner_opted_in(db):
    """These tests cover normal operation, so the owner has already texted JOIN.
    Opt-in behaviour itself is tested in test_consent.py."""
    db.set_meta("opted_in", "1")


# --------------------------------------------------------------- assistant
def test_new_instance_is_seeded_with_defaults(assistant):
    types = [s.type for s in store.list_sections(assistant.db)]
    assert types == ["networking", "quote"]
    assert len(store.list_items(assistant.db, "quote_of_the_day")) > 20
    assert assistant.db.get_meta("send_time") == "07:30"


def test_seeding_runs_once(settings, db, channel):
    Assistant(settings, db=db, channel=channel)
    store.remove_section(db, "networking")
    Assistant(settings, db=db, channel=channel)  # restart
    assert [s.type for s in store.list_sections(db)] == ["quote"]


def test_strangers_are_ignored(assistant, channel):
    assert assistant.reply_to("+19995550000", "help") is None
    assert channel.sent == []
    assert assistant.db.query("SELECT * FROM messages") == []


def test_owner_gets_reply_and_texts_are_logged(assistant, channel):
    assistant.reply_to("+1 (206) 555-0123", "help")
    assert channel.sent[0][1].startswith("Personal Assistant: your personal daily reminder service.")
    kinds = [(m["direction"], m["kind"]) for m in assistant.db.query("SELECT * FROM messages")]
    assert kinds == [("in", "request"), ("out", "response")]


def test_inbound_goes_to_agent_when_not_a_command(settings, db, channel):
    llm = FakeLLM([response(text_block("You have 0 connections."))])
    a = Assistant(settings, db=db, channel=channel, llm=llm)
    assert a.handle_inbound(OWNER, "how many people am I tracking?") == "You have 0 connections."


def test_rate_limit(settings, db, channel):
    a = Assistant(Settings(**{**settings.__dict__, "rate_limit_per_hour": 2}), db=db, channel=channel)
    a.handle_inbound(OWNER, "help")
    a.handle_inbound(OWNER, "help")
    assert a.handle_inbound(OWNER, "help") == RATE_LIMIT_REPLY


def test_daily_reminder_sent_once_per_day(assistant, channel):
    assert assistant.send_daily_reminder(TODAY) is not None
    assert assistant.send_daily_reminder(TODAY) is None
    assert len(channel.sent) == 1
    assert assistant.send_daily_reminder(TODAY, force=True) is not None


def test_paused_reminder_not_sent(assistant, channel):
    assistant.handle_inbound(OWNER, "pause")
    assert assistant.send_daily_reminder(TODAY) is None
    assert channel.sent == []


def test_reminder_due(assistant):
    tz = assistant.tz
    with patch.object(Assistant, "now", return_value=datetime(2026, 3, 10, 7, 29, tzinfo=tz)):
        assert not assistant.reminder_due()
    with patch.object(Assistant, "now", return_value=datetime(2026, 3, 10, 7, 30, tzinfo=tz)):
        assert assistant.reminder_due()
        assistant.send_daily_reminder(date(2026, 3, 10))
        assert not assistant.reminder_due()


def test_scheduler_tick_sends_when_due(assistant, channel):
    with patch.object(Assistant, "now", return_value=datetime(2026, 3, 10, 9, 0, tzinfo=assistant.tz)):
        assert ReminderScheduler(assistant).tick() is True
        assert ReminderScheduler(assistant).tick() is False
    assert len(channel.sent) == 1


def test_scheduler_survives_send_failure(assistant):
    with patch.object(Assistant, "reminder_due", return_value=True), \
         patch.object(Assistant, "send_daily_reminder", side_effect=RuntimeError("network down")):
        assert ReminderScheduler(assistant).tick() is False


# ---------------------------------------------------------------- security
def test_phone_normalisation_and_owner_check():
    assert normalize_phone(" +1 (206) 555-0123 ") == "+12065550123"
    assert is_owner("+12065550123", OWNER)
    assert not is_owner("+12065550124", OWNER)
    assert not is_owner("+12065550123", "")


def test_sanitize_inbound():
    assert sanitize_inbound("  hi\x00\x07 there \n", 100) == "hi there"
    assert sanitize_inbound("x" * 50, 10) == "x" * 10


def test_twilio_signature_roundtrip_and_tamper():
    params = {"From": OWNER, "Body": "done 1"}
    sig = twilio_signature("secret", "https://example.com/sms", params)
    assert verify_twilio_signature("secret", "https://example.com/sms", params, sig)
    assert not verify_twilio_signature("secret", "https://example.com/sms", {**params, "Body": "x"}, sig)
    assert not verify_twilio_signature("other", "https://example.com/sms", params, sig)
    assert not verify_twilio_signature("secret", "https://example.com/sms", params, "")


def test_twilio_signature_matches_official_library():
    # Expected value computed with twilio.request_validator.RequestValidator.
    params = {"From": "+12065550123", "Body": "Done 1 & 2 — thanks!", "To": "+18005551212",
              "MessageSid": "SM123"}
    assert twilio_signature("my_token", "https://abc.ngrok-free.app/sms", params) == \
        "OylIgNSkzenK6U0GY44c4CsuYcc="


def test_config_validation():
    Settings(owner_phone=OWNER).validate()
    with pytest.raises(ConfigError):
        Settings(owner_phone="206-555-0123").validate()
    with pytest.raises(ConfigError):
        Settings(default_send_time="25:00").validate()
    with pytest.raises(ConfigError, match="TWILIO_AUTH_TOKEN"):
        Settings(channel="twilio", owner_phone=OWNER, twilio_account_sid="AC1",
                 twilio_from_number="+12065550000", public_url="https://x").validate()


# ---------------------------------------------------------------- channels
def test_split_message():
    assert split_message("short") == ["short"]
    body = "\n\n".join(["a" * 900, "b" * 900])
    assert split_message(body) == ["a" * 900, "b" * 900]
    long_para = " ".join(["word"] * 1000)
    chunks = split_message(long_para, limit=100)
    assert all(len(c) <= 100 for c in chunks) and " ".join(chunks) == long_para


class _FakeResp:
    def __init__(self, status):
        self.status_code, self.text = status, ""

    def raise_for_status(self):
        raise RuntimeError(f"HTTP {self.status_code}")


class _FakeSession:
    def __init__(self, status=201):
        self.status, self.posts = status, []

    def post(self, url, data, auth, timeout):
        self.posts.append((url, data, auth))
        return _FakeResp(self.status)


def test_twilio_channel_posts_message():
    session = _FakeSession()
    TwilioChannel("AC123", "tok", "+12065550000", session=session).send(OWNER, "hello")
    url, data, auth = session.posts[0]
    assert url.endswith("/Accounts/AC123/Messages.json")
    assert data == {"To": OWNER, "From": "+12065550000", "Body": "hello"}
    assert auth == ("AC123", "tok")


def test_twilio_channel_uses_messaging_service_when_set():
    session = _FakeSession()
    TwilioChannel("AC1", "t", "+12065550000", session=session,
                  messaging_service_sid="MG123").send(OWNER, "hi")
    data = session.posts[0][1]
    assert data == {"To": OWNER, "MessagingServiceSid": "MG123", "Body": "hi"}


def test_messaging_service_sid_format_checked():
    with pytest.raises(ConfigError):
        Settings(twilio_messaging_service_sid="AB123").validate()


def test_twilio_channel_raises_on_error():
    with pytest.raises(RuntimeError):
        TwilioChannel("AC1", "t", "+1", session=_FakeSession(status=400)).send(OWNER, "x")


# ------------------------------------------------------------------ server
@pytest.fixture
def twilio_assistant(tmp_path, db):
    settings = Settings(data_dir=tmp_path, owner_phone=OWNER, channel="console",
                        twilio_auth_token="tok", public_url="https://pa.example.com")
    return Assistant(settings, db=db, channel=ConsoleChannel(printer=lambda *_: None))


def _wait_for_worker(app):
    executor = app.extensions["pa_executor"]
    executor.shutdown(wait=True)


def test_server_rejects_bad_signature(twilio_assistant):
    app = create_app(twilio_assistant)
    resp = app.test_client().post("/sms", data={"From": OWNER, "Body": "help"},
                                  headers={"X-Twilio-Signature": "forged"})
    assert resp.status_code == 403


def test_server_accepts_signed_request_and_replies(twilio_assistant):
    app = create_app(twilio_assistant)
    params = {"From": OWNER, "Body": "help"}
    sig = twilio_signature("tok", "https://pa.example.com/sms", params)
    resp = app.test_client().post("/sms", data=params, headers={"X-Twilio-Signature": sig})
    assert resp.status_code == 200 and b"<Response>" in resp.data
    _wait_for_worker(app)
    assert twilio_assistant.channel.sent[0][1].startswith("Personal Assistant: your personal daily reminder service.")


def test_health(twilio_assistant):
    assert create_app(twilio_assistant).test_client().get("/health").json == {"status": "ok"}


# ------------------------------------------------------- delivery failures
class _FlakyChannel(ConsoleChannel):
    """Fails the first `failures` sends, then works."""

    def __init__(self, failures):
        super().__init__(printer=lambda *_: None)
        self.failures = failures

    def send(self, to, body):
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError("provider rejected message")
        super().send(to, body)


def test_retry_resends_same_text_without_rebuilding(settings, db):
    a = Assistant(settings, db=db, channel=_FlakyChannel(failures=1))
    with pytest.raises(RuntimeError):
        a.send_daily_reminder(TODAY)
    with patch("pa.app.build_reminder", side_effect=AssertionError("must not rebuild")):
        body = a.send_daily_reminder(TODAY)
    assert a.channel.sent == [(OWNER, body)]
    # Only one quote was rotated, despite two attempts.
    shown = db.query("SELECT COUNT(*) AS n FROM list_items WHERE last_shown IS NOT NULL")[0]["n"]
    assert shown == 1


def test_next_day_builds_fresh_message(settings, db):
    a = Assistant(settings, db=db, channel=_FlakyChannel(failures=1))
    with pytest.raises(RuntimeError):
        a.send_daily_reminder(TODAY)
    a.send_daily_reminder(date(2026, 3, 11))
    assert "Wednesday" in a.channel.sent[0][1]


def test_scheduler_backs_off_exponentially(assistant):
    now = [1000.0]
    sched = ReminderScheduler(assistant, base_backoff=60, max_backoff=200, clock=lambda: now[0])
    with patch.object(Assistant, "reminder_due", return_value=True), \
         patch.object(Assistant, "send_daily_reminder", side_effect=RuntimeError("down")) as send:
        sched.tick()                       # fail 1 -> wait 60s
        now[0] += 30; sched.tick()         # still waiting: no attempt
        assert send.call_count == 1
        now[0] += 31; sched.tick()         # fail 2 -> wait 120s
        now[0] += 121; sched.tick()        # fail 3 -> capped at 200s
        assert send.call_count == 3 and sched._retry_at == now[0] + 200
    with patch.object(Assistant, "reminder_due", return_value=True), \
         patch.object(Assistant, "send_daily_reminder", return_value="ok"):
        now[0] += 201
        assert sched.tick() is True and sched.failures == 0
