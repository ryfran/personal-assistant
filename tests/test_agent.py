import json

from pa import store
from pa.agent import MAX_TOOL_ROUNDS, SYSTEM_PROMPT, handle_request
from pa.llm import LLMUnavailable
from pa.tools import TOOLS, ToolContext, api_tool_definitions, run_tool

from conftest import FakeLLM, TODAY, response, text_block, tool_block


def test_agent_runs_tools_then_replies(db):
    store.add_section(db, "networking", "Networking")
    llm = FakeLLM([
        response(tool_block("add_section", {"type": "quote", "title": "Quote", "position": "bottom"})),
        response(text_block("Added a Quote section at the bottom.")),
    ])
    result = handle_request(db, llm, "Add a quote at the bottom of each message", TODAY)
    assert result.reply == "Added a Quote section at the bottom."
    assert result.changes == ["added section 'Quote'"]
    assert [s.type for s in store.list_sections(db)] == ["networking", "quote"]

    # Second call must carry the tool result for the first call's tool_use id.
    second = llm.calls[1]["messages"]
    tool_result = second[-1]["content"][0]
    assert tool_result["type"] == "tool_result" and tool_result["tool_use_id"] == "tu_1"
    assert llm.calls[0]["system"] == SYSTEM_PROMPT


def test_multiple_tool_calls_return_results_in_one_message(db):
    llm = FakeLLM([
        response(
            tool_block("add_connection", {"name": "Ana"}, id_="a"),
            tool_block("add_connection", {"name": "Ben", "priority": "high"}, id_="b"),
        ),
        response(text_block("Added Ana and Ben.")),
    ])
    handle_request(db, llm, "add Ana and Ben (high priority)", TODAY)
    results = llm.calls[1]["messages"][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["a", "b"]
    assert store.get_connection(db, "Ben")["priority"] == 1


def test_tool_errors_go_back_to_model(db):
    llm = FakeLLM([
        response(tool_block("remove_connection", {"name": "Nobody"})),
        response(text_block("I couldn't find Nobody.")),
    ])
    result = handle_request(db, llm, "remove Nobody", TODAY)
    err = llm.calls[1]["messages"][-1]["content"][0]
    assert err["is_error"] is True and "No connection" in err["content"]
    assert result.reply == "I couldn't find Nobody."


def test_user_text_and_history_in_prompt(db):
    db.log_message("out", "reminder", "GOOD MORNING reminder body")
    llm = FakeLLM([response(text_block("ok"))])
    handle_request(db, llm, "what did you send me today?", TODAY, "America/Chicago")
    prompt = llm.calls[0]["messages"][0]["content"]
    assert "GOOD MORNING reminder body" in prompt
    assert "<user_text>\nwhat did you send me today?\n</user_text>" in prompt
    assert "2026-03-10" in prompt and "America/Chicago" in prompt


def test_refusal_gives_polite_reply(db):
    llm = FakeLLM([response(text_block(""), stop_reason="refusal")])
    assert "can't help" in handle_request(db, llm, "x", TODAY).reply


def test_llm_unavailable_reports_partial_progress(db):
    llm = FakeLLM([
        response(tool_block("add_connection", {"name": "Ana"})),
        LLMUnavailable("down"),
    ])
    result = handle_request(db, llm, "add Ana", TODAY)
    assert result.reply.startswith("Partly done (added connection Ana)")


def test_round_limit_still_reports_changes(db):
    calls = [response(tool_block("list_sections", {}, id_=f"t{i}")) for i in range(MAX_TOOL_ROUNDS)]
    result = handle_request(db, FakeLLM(calls), "loop forever", TODAY)
    assert "stopped before finishing" in result.reply


def test_empty_reply_falls_back_to_change_summary(db):
    llm = FakeLLM([
        response(tool_block("add_connection", {"name": "Ana"})),
        response(),
    ])
    assert handle_request(db, llm, "add Ana", TODAY).reply == "Done: added connection Ana."


# --------------------------------------------------------------------- tools
def test_tool_definitions_are_well_formed():
    names = [t["name"] for t in api_tool_definitions()]
    assert len(names) == len(set(names)) == len(TOOLS)
    for t in api_tool_definitions():
        schema = t["input_schema"]
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert set(schema["required"]) <= set(schema["properties"])


def test_run_tool_unknown_and_bad_input(db):
    ctx = ToolContext(db=db, today=TODAY)
    assert run_tool(ctx, "rm_rf", {}) == ("Unknown tool 'rm_rf'", True)
    assert run_tool(ctx, "add_connection", {})[1] is True
    assert run_tool(ctx, "add_connection", "not a dict")[1] is True


def test_update_settings_validation(db):
    ctx = ToolContext(db=db, today=TODAY)
    assert run_tool(ctx, "update_settings", {"send_time": "7am"})[1] is True
    assert run_tool(ctx, "update_settings", {"timezone": "Mars/Base"})[1] is True
    out, err = run_tool(ctx, "update_settings", {"send_time": "06:45", "timezone": "America/New_York"})
    assert not err and json.loads(out)["send_time"] == "06:45"


def test_mark_contacted_rejects_future(db):
    ctx = ToolContext(db=db, today=TODAY)
    run_tool(ctx, "add_connection", {"name": "Ana"})
    out, err = run_tool(ctx, "mark_contacted", {"name": "Ana", "date": "2030-01-01"})
    assert err and "future" in out


def test_feature_request_tool(db):
    ctx = ToolContext(db=db, today=TODAY)
    run_tool(ctx, "record_feature_request", {"request": "Sync with Google Calendar"})
    assert db.query_one("SELECT request FROM feature_requests")["request"] == "Sync with Google Calendar"


def test_preview_tool_is_read_only(db):
    ctx = ToolContext(db=db, today=TODAY)
    store.add_section(db, "networking", "Networking")
    store.add_connection(db, "Ana")
    out, _ = run_tool(ctx, "preview_reminder", {})
    assert "Ana" in json.loads(out)["preview"]
    assert store.latest_prompts(db) == []


# ---------------------------------------------------------------- llm client
class _RecordingSDK:
    """Stands in for anthropic.Anthropic(); records the kwargs of each call."""

    def __init__(self):
        self.kwargs = None
        outer = self

        class _Messages:
            def create(self, **kwargs):
                outer.kwargs = kwargs
                return response(text_block("ok"))

        self.beta = type("Beta", (), {"messages": _Messages()})()


def test_haiku_requests_omit_fallbacks():
    from pa.llm import LLMClient

    sdk = _RecordingSDK()
    LLMClient("claude-haiku-5-5", client=sdk).create(system="s", messages=[])
    assert sdk.kwargs["model"] == "claude-haiku-5-5"
    assert "fallbacks" not in sdk.kwargs and "betas" not in sdk.kwargs
    assert sdk.kwargs["output_config"] == {"effort": "medium"}


def test_opus_requests_include_fallbacks():
    from pa.llm import FALLBACK_BETA, LLMClient

    sdk = _RecordingSDK()
    LLMClient("claude-opus-5-5", client=sdk).create(system="s", messages=[])
    assert sdk.kwargs["fallbacks"] == "default" and sdk.kwargs["betas"] == [FALLBACK_BETA]
