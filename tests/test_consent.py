from pa import consent, store

from conftest import OWNER, TODAY


def test_nothing_sent_before_opt_in(assistant, channel):
    assert assistant.send_daily_reminder(TODAY) is None
    assert assistant.send_daily_reminder(TODAY, force=True) is None   # force can't bypass consent
    assert channel.sent == []


def test_other_texts_before_opt_in_get_join_prompt(assistant):
    assert assistant.handle_inbound(OWNER, "add Jane") == consent.NOT_SUBSCRIBED
    assert store.list_connections(assistant.db) == []


def test_join_opts_in_with_confirmation(assistant, channel):
    reply = assistant.reply_to(OWNER, "Join")
    assert reply == consent.OPT_IN_CONFIRMATION
    assert "STOP" in reply and "HELP" in reply and "rates may apply" in reply
    assert consent.is_opted_in(assistant.db)
    assert assistant.db.get_meta("opted_in_at")
    assert assistant.send_daily_reminder(TODAY) is not None
    assert assistant.handle_inbound(OWNER, "subscribe") == consent.ALREADY_SUBSCRIBED


def test_stop_opts_out_silently(assistant, channel):
    assistant.reply_to(OWNER, "JOIN")
    assert assistant.reply_to(OWNER, "STOP.") is None
    assert not consent.is_opted_in(assistant.db)
    assert channel.sent[-1][1] == consent.OPT_IN_CONFIRMATION   # nothing sent after STOP
    assert assistant.send_daily_reminder(TODAY) is None


def test_stop_honoured_even_when_rate_limited(assistant):
    assistant.handle_inbound(OWNER, "join")
    for _ in range(assistant.settings.rate_limit_per_hour):
        assistant.handle_inbound(OWNER, "help")
    assert assistant.handle_inbound(OWNER, "unsubscribe") is None
    assert not consent.is_opted_in(assistant.db)


def test_twilio_start_resubscribes_silently(assistant):
    assistant.handle_inbound(OWNER, "join")
    assistant.handle_inbound(OWNER, "stop")
    assert assistant.handle_inbound(OWNER, "START") is None
    assert consent.is_opted_in(assistant.db)


def test_strangers_cannot_opt_in(assistant):
    assert assistant.handle_inbound("+19995550000", "JOIN") is None
    assert not consent.is_opted_in(assistant.db)


def test_consent_changes_are_logged(assistant):
    assistant.handle_inbound(OWNER, "join")
    assistant.handle_inbound(OWNER, "stop")
    actions = [r["action"] for r in assistant.db.query("SELECT action FROM change_log WHERE source='sms'")]
    assert actions == ["opt_in", "opt_out"]


def test_help_before_opt_in_uses_registered_line(assistant):
    reply = assistant.handle_inbound(OWNER, "HELP")
    assert reply == consent.HELP_COMPLIANCE + "\nText JOIN to start your daily reminder."
    assert not consent.is_opted_in(assistant.db)
