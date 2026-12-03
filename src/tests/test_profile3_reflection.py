"""
tests/test_profile3_reflection.py

Covers profiles/profile_3/reflection.py: the bounded sanity-check gate
that flags anything contradicting the Obsidian persona document (the
"option 2" design -- not a passive journal). No real Anthropic API calls
are made here: call_sanity_check_llm and maybe_reflect are exercised
against a fake client object with the same client.messages.create(...)
shape as the real SDK.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from profiles.profile_3.reflection import (
    load_persona,
    summarize_cycle,
    build_sanity_check_prompt,
    SANITY_CHECK_INSTRUCTIONS,
    _parse_sanity_check_response,
    call_sanity_check_llm,
    write_reflection_log,
    maybe_reflect,
    STATUS_OK,
    STATUS_FLAGGED,
    STATUS_UNAVAILABLE,
)
from profiles.profile_3.sleeves import SLEEVE_NAMES


# ---------------------------------------------------------------------------
# Fakes standing in for the Anthropic SDK -- same shape as the real client
# (client.messages.create(**kwargs) -> response.content[0].text), so
# call_sanity_check_llm's code path is exercised without any network call.
# Each fake content block carries type="text" because call_sanity_check_llm
# searches response.content for the first block whose type is "text" --
# it can't assume content[0] is always the answer, since extended thinking
# can return a leading non-text (e.g. "thinking") block first.
# ---------------------------------------------------------------------------

class FakeMessages:
    def __init__(self, response_text=None, raise_exc=None):
        self.response_text = response_text
        self.raise_exc = raise_exc
        self.last_kwargs = None

    def create(self, **kwargs):
        self.last_kwargs = kwargs
        if self.raise_exc:
            raise self.raise_exc
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.response_text)])


class FakeClient:
    def __init__(self, response_text=None, raise_exc=None):
        self.messages = FakeMessages(response_text, raise_exc)


def _diagnostics(rebalanced_sleeves=(), extra=None):
    """Builds a diagnostics dict covering all SLEEVE_NAMES, with the given
    subset marked as rebalanced (and `extra` attached to momentum if it's
    one of them and extra is provided)."""
    diagnostics = {}
    for name in SLEEVE_NAMES:
        rebalanced = name in rebalanced_sleeves
        diagnostics[name] = {
            "rebalanced": rebalanced,
            "raw_scores": None,
            "extra": extra if (rebalanced and name == "momentum") else None,
        }
    return diagnostics


# ---------------------------------------------------------------------------
# load_persona
# ---------------------------------------------------------------------------

def test_load_persona_reads_existing_file(tmp_path):
    persona_file = tmp_path / "persona.md"
    persona_file.write_text("# Profile 3 persona\nSome rules here.", encoding="utf-8")

    result = load_persona(persona_file)

    assert result == "# Profile 3 persona\nSome rules here."


def test_load_persona_missing_file_returns_none(tmp_path):
    assert load_persona(tmp_path / "does_not_exist.md") is None


def test_load_persona_unreadable_path_returns_none(tmp_path):
    # A directory path exists but isn't readable as text -> OSError, caught.
    assert load_persona(tmp_path) is None


# ---------------------------------------------------------------------------
# summarize_cycle
# ---------------------------------------------------------------------------

def test_summarize_cycle_skips_sleeves_that_did_not_rebalance():
    diagnostics = _diagnostics(rebalanced_sleeves=())
    previous_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}

    summary = summarize_cycle(diagnostics, previous_state, updated_state, "2026-12-03")

    assert "Cycle date: 2026-12-03" in summary
    for name in SLEEVE_NAMES:
        assert name.upper() not in summary


def test_summarize_cycle_reports_added_removed_kept():
    diagnostics = _diagnostics(rebalanced_sleeves=("value",))
    previous_state = {"value": {"holdings": {"AAA": 1, "BBB": 1}}}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state["value"] = {"holdings": {"BBB": 1, "CCC": 1}}

    summary = summarize_cycle(diagnostics, previous_state, updated_state, "2026-12-03")

    assert "VALUE sleeve rebalanced today" in summary
    assert "Added: CCC" in summary
    assert "Removed: AAA" in summary
    assert "Kept: BBB" in summary


def test_summarize_cycle_handles_missing_previous_sleeve_entry():
    # previous_state has no entry at all for this sleeve (e.g. first-ever run)
    diagnostics = _diagnostics(rebalanced_sleeves=("quality",))
    previous_state = {}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state["quality"] = {"holdings": {"AAA": 1}}

    summary = summarize_cycle(diagnostics, previous_state, updated_state, "2026-12-03")

    assert "Added: AAA" in summary
    assert "Removed: (none)" in summary
    assert "Kept: (none)" in summary


def test_summarize_cycle_includes_crash_indicator_when_active():
    diagnostics = _diagnostics(
        rebalanced_sleeves=("momentum",),
        extra={"crash_active": True, "momentum_beta": -0.25},
    )
    previous_state = {"momentum": {"holdings": {}}}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state["momentum"] = {"holdings": {"AAA": 1}}

    summary = summarize_cycle(diagnostics, previous_state, updated_state, "2026-12-03")

    assert "Crash indicator ACTIVE this cycle" in summary
    assert "-0.250" in summary


def test_summarize_cycle_reports_inactive_crash_indicator_with_beta():
    diagnostics = _diagnostics(
        rebalanced_sleeves=("momentum",),
        extra={"crash_active": False, "momentum_beta": 0.8},
    )
    previous_state = {"momentum": {"holdings": {}}}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state["momentum"] = {"holdings": {"AAA": 1}}

    summary = summarize_cycle(diagnostics, previous_state, updated_state, "2026-12-03")

    assert "Crash indicator not active" in summary
    assert "0.800" in summary


def test_summarize_cycle_omits_crash_line_when_no_extra():
    diagnostics = _diagnostics(rebalanced_sleeves=("momentum",), extra=None)
    previous_state = {"momentum": {"holdings": {}}}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state["momentum"] = {"holdings": {"AAA": 1}}

    summary = summarize_cycle(diagnostics, previous_state, updated_state, "2026-12-03")

    assert "Crash indicator" not in summary


# ---------------------------------------------------------------------------
# build_sanity_check_prompt
# ---------------------------------------------------------------------------

def test_build_sanity_check_prompt_includes_instructions_and_summary():
    prompt = build_sanity_check_prompt("SOME CYCLE SUMMARY TEXT")

    assert SANITY_CHECK_INSTRUCTIONS in prompt
    assert "SOME CYCLE SUMMARY TEXT" in prompt
    assert "Today's sleeve changes:" in prompt


# ---------------------------------------------------------------------------
# _parse_sanity_check_response
# ---------------------------------------------------------------------------

def test_parse_response_status_ok_with_note():
    flagged, concerns, note = _parse_sanity_check_response("STATUS: OK\nEverything looks consistent.")
    assert flagged is False
    assert concerns == []
    assert note == "Everything looks consistent."


def test_parse_response_status_ok_no_note():
    flagged, concerns, note = _parse_sanity_check_response("STATUS: OK")
    assert flagged is False
    assert concerns == []
    assert note == ""


def test_parse_response_status_flagged_with_bullets_and_note():
    text = (
        "STATUS: FLAGGED\n"
        "- excludes ticker X per persona section 2, but X was added\n"
        "- cap of 20 positions stated, but 25 were held\n"
        "This cycle looks off. Please review before committing."
    )
    flagged, concerns, note = _parse_sanity_check_response(text)

    assert flagged is True
    assert concerns == [
        "excludes ticker X per persona section 2, but X was added",
        "cap of 20 positions stated, but 25 were held",
    ]
    assert note == "This cycle looks off. Please review before committing."


def test_parse_response_empty_text_fails_safe_to_flagged():
    flagged, concerns, note = _parse_sanity_check_response("")
    assert flagged is True
    assert concerns == ["Empty response from sanity-check model."]
    assert note == ""


def test_parse_response_unrecognized_format_fails_safe_to_flagged():
    text = "I think this all looks fine, no issues."
    flagged, concerns, note = _parse_sanity_check_response(text)

    assert flagged is True
    assert "Could not parse sanity-check response format" in concerns[0]
    assert text in concerns[0]


def test_parse_response_is_case_insensitive_on_status_line():
    flagged, _, _ = _parse_sanity_check_response("status: ok")
    assert flagged is False

    flagged, _, _ = _parse_sanity_check_response("status: flagged\n- something")
    assert flagged is True


# ---------------------------------------------------------------------------
# call_sanity_check_llm
# ---------------------------------------------------------------------------

def test_call_sanity_check_llm_returns_unavailable_when_persona_missing():
    result = call_sanity_check_llm(None, "some cycle summary", client=FakeClient("STATUS: OK"))

    assert result["status"] == STATUS_UNAVAILABLE
    assert result["concerns"] == []
    assert "Persona document could not be loaded" in result["note"]
    assert result["raw_response"] is None


def test_call_sanity_check_llm_returns_ok_on_clean_response():
    client = FakeClient("STATUS: OK\nNothing unusual.")
    result = call_sanity_check_llm("persona text", "cycle summary", client=client)

    assert result["status"] == STATUS_OK
    assert result["concerns"] == []
    assert result["note"] == "Nothing unusual."
    assert result["raw_response"] == "STATUS: OK\nNothing unusual."


def test_call_sanity_check_llm_returns_flagged_on_contradiction():
    client = FakeClient("STATUS: FLAGGED\n- violates exclusion rule\nReview needed.")
    result = call_sanity_check_llm("persona text", "cycle summary", client=client)

    assert result["status"] == STATUS_FLAGGED
    assert result["concerns"] == ["violates exclusion rule"]
    assert result["note"] == "Review needed."


def test_call_sanity_check_llm_passes_persona_as_system_and_prompt_as_user_message():
    client = FakeClient("STATUS: OK")
    call_sanity_check_llm("MY PERSONA TEXT", "MY CYCLE SUMMARY", client=client)

    kwargs = client.messages.last_kwargs
    assert kwargs["system"] == "MY PERSONA TEXT"
    assert "MY CYCLE SUMMARY" in kwargs["messages"][0]["content"]


def test_call_sanity_check_llm_returns_unavailable_on_api_error():
    client = FakeClient(raise_exc=RuntimeError("connection reset"))
    result = call_sanity_check_llm("persona text", "cycle summary", client=client)

    assert result["status"] == STATUS_UNAVAILABLE
    assert result["concerns"] == []
    assert "Sanity-check API call failed" in result["note"]
    assert "connection reset" in result["note"]
    assert result["raw_response"] is None


def test_call_sanity_check_llm_returns_unavailable_when_client_construction_fails(monkeypatch):
    import sys
    import types

    fake_anthropic = types.ModuleType("anthropic")

    class ExplodingAnthropic:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("no API key configured")

    fake_anthropic.Anthropic = ExplodingAnthropic
    monkeypatch.setitem(sys.modules, "anthropic", fake_anthropic)

    result = call_sanity_check_llm("persona text", "cycle summary", client=None)

    assert result["status"] == STATUS_UNAVAILABLE
    assert "Could not initialize Anthropic client" in result["note"]


def test_call_sanity_check_llm_finds_text_block_after_leading_thinking_block():
    # Regression test: extended thinking can return a non-text block (e.g.
    # a ThinkingBlock) as content[0], with the real answer in a later block.
    # call_sanity_check_llm must search for the text block by type, not
    # assume content[0] is always it.
    class ThinkingThenTextMessages:
        def create(self, **kwargs):
            return SimpleNamespace(content=[
                SimpleNamespace(type="thinking", text="internal reasoning, not the answer"),
                SimpleNamespace(type="text", text="STATUS: OK\nAll good."),
            ])

    class ThinkingThenTextClient:
        def __init__(self):
            self.messages = ThinkingThenTextMessages()

    result = call_sanity_check_llm("persona text", "cycle summary", client=ThinkingThenTextClient())

    assert result["status"] == STATUS_OK
    assert result["raw_response"] == "STATUS: OK\nAll good."


# ---------------------------------------------------------------------------
# write_reflection_log
# ---------------------------------------------------------------------------

def test_write_reflection_log_appends_jsonl(tmp_path):
    log_path = tmp_path / "subdir" / "reflections.jsonl"
    result1 = {"status": STATUS_OK, "concerns": [], "note": "fine", "raw_response": "STATUS: OK"}
    result2 = {"status": STATUS_FLAGGED, "concerns": ["x"], "note": "hmm", "raw_response": "STATUS: FLAGGED\n- x"}

    write_reflection_log("2026-12-01", result1, path=log_path)
    write_reflection_log("2026-12-02", result2, path=log_path)

    lines = log_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2

    entry1 = json.loads(lines[0])
    entry2 = json.loads(lines[1])
    assert entry1["as_of_date"] == "2026-12-01"
    assert entry1["status"] == STATUS_OK
    assert "logged_at" in entry1
    assert entry2["as_of_date"] == "2026-12-02"
    assert entry2["status"] == STATUS_FLAGGED
    assert entry2["concerns"] == ["x"]


def test_write_reflection_log_creates_parent_directory(tmp_path):
    log_path = tmp_path / "does" / "not" / "exist" / "reflections.jsonl"
    write_reflection_log("2026-12-03", {"status": STATUS_OK, "concerns": [], "note": "", "raw_response": None},
                          path=log_path)
    assert log_path.exists()


# ---------------------------------------------------------------------------
# maybe_reflect
# ---------------------------------------------------------------------------

def test_maybe_reflect_returns_none_and_logs_nothing_when_no_sleeve_rebalanced(tmp_path):
    log_path = tmp_path / "reflections.jsonl"
    diagnostics = _diagnostics(rebalanced_sleeves=())
    previous_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}

    result = maybe_reflect(diagnostics, previous_state, updated_state, "2026-12-03",
                            persona_text="persona", client=FakeClient("STATUS: OK"), log_path=log_path)

    assert result is None
    assert not log_path.exists()


def test_maybe_reflect_runs_and_logs_when_a_sleeve_rebalanced(tmp_path):
    log_path = tmp_path / "reflections.jsonl"
    diagnostics = _diagnostics(rebalanced_sleeves=("value",))
    previous_state = {"value": {"holdings": {"AAA": 1}}}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state["value"] = {"holdings": {"BBB": 1}}

    client = FakeClient("STATUS: OK\nLooks fine.")
    result = maybe_reflect(diagnostics, previous_state, updated_state, "2026-12-03",
                            persona_text="persona text", client=client, log_path=log_path)

    assert result["status"] == STATUS_OK
    assert log_path.exists()
    logged = json.loads(log_path.read_text(encoding="utf-8").strip())
    assert logged["as_of_date"] == "2026-12-03"
    assert logged["status"] == STATUS_OK


def test_maybe_reflect_loads_persona_itself_when_not_provided(tmp_path, monkeypatch):
    log_path = tmp_path / "reflections.jsonl"
    diagnostics = _diagnostics(rebalanced_sleeves=("value",))
    previous_state = {"value": {"holdings": {}}}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state["value"] = {"holdings": {"AAA": 1}}

    calls = []

    def fake_load_persona(path):
        calls.append(path)
        return "loaded persona text"

    monkeypatch.setattr("profiles.profile_3.reflection.load_persona", fake_load_persona)

    client = FakeClient("STATUS: OK")
    maybe_reflect(diagnostics, previous_state, updated_state, "2026-12-03",
                  persona_text=None, client=client, log_path=log_path)

    assert len(calls) == 1  # load_persona called exactly once since persona_text wasn't given


def test_maybe_reflect_does_not_load_persona_when_explicitly_provided(monkeypatch, tmp_path):
    log_path = tmp_path / "reflections.jsonl"
    diagnostics = _diagnostics(rebalanced_sleeves=("value",))
    previous_state = {"value": {"holdings": {}}}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state["value"] = {"holdings": {"AAA": 1}}

    def exploding_load_persona(path):
        raise AssertionError("load_persona should not be called when persona_text is provided")

    monkeypatch.setattr("profiles.profile_3.reflection.load_persona", exploding_load_persona)

    client = FakeClient("STATUS: OK")
    result = maybe_reflect(diagnostics, previous_state, updated_state, "2026-12-03",
                            persona_text="already have this", client=client, log_path=log_path)

    assert result["status"] == STATUS_OK


def test_maybe_reflect_surfaces_unavailable_status_and_still_logs(tmp_path):
    log_path = tmp_path / "reflections.jsonl"
    diagnostics = _diagnostics(rebalanced_sleeves=("quality",))
    previous_state = {"quality": {"holdings": {}}}
    updated_state = {name: {"holdings": {}} for name in SLEEVE_NAMES}
    updated_state["quality"] = {"holdings": {"AAA": 1}}

    result = maybe_reflect(diagnostics, previous_state, updated_state, "2026-12-03",
                            persona_text=None, client=FakeClient("STATUS: OK"), log_path=log_path)

    # persona_text=None and no monkeypatched load_persona -> real load_persona() is used,
    # which will return None unless the real Obsidian vault path happens to exist on this
    # machine -- either way, the call must never raise, and must always log something.
    assert result is not None
    assert result["status"] in (STATUS_OK, STATUS_UNAVAILABLE)
    assert log_path.exists()