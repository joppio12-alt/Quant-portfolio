"""
tests/test_edgar_feed_backfill.py

Unit tests for profiles/profile_4/edgar_feed.py's run_historical_backfill_
scan(), added 2026-12-16 after a 10%-sample validation run (see
claude/profile-4-event-driven-research.md) turned up a deal
(Norfolk Southern/Union Pacific) that was still genuinely open despite
being found via a "scan everything, from the start of time" state={}
call -- i.e. this project's state-tracking had never actually watched
for it, since the real runner/live-scan wiring doesn't exist yet. This
formalizes "run a one-off full-history scan AND save its resulting
state" as a named, deliberate capability instead of "pass state={} and
remember to handle the state yourself" tribal knowledge.

No real network calls here -- scan_universe_for_new_deals itself is
mocked out, since this function's own job (call it with state={}, then
persist whatever state it returns) is what's under test, not the
network/parsing pipeline underneath it (that's covered elsewhere, e.g.
tests/test_edgar_feed_deal_role.py, tests/test_edgar_feed_llm_extraction.py).

Run: pytest tests/test_edgar_feed_backfill.py
"""

from unittest.mock import patch

from profiles.profile_4.edgar_feed import run_historical_backfill_scan


def _fake_scan(us_tickers, cik_mapping=None, state=None, name_mapping=None,
               use_llm_fallback=True, llm_client=None, max_llm_calls=None):
    # Records what it was called with via a mutable attribute on the
    # function object itself, so the test can assert on it without
    # needing a class-based fake.
    _fake_scan.last_state_arg = state
    fake_deals = [{"ticker": "ACME", "confident": True}]
    fake_resulting_state = {"ACME": "0001-26-000099"}
    return fake_deals, fake_resulting_state


def test_calls_scan_with_empty_state_regardless_of_any_prior_state():
    saved = {}

    def fake_save(state):
        saved["state"] = state

    with patch("profiles.profile_4.edgar_feed.scan_universe_for_new_deals", side_effect=_fake_scan):
        deals = run_historical_backfill_scan(
            ["ACME"], cik_mapping={"ACME": 1}, name_mapping={"ACME": "Acme Corp"},
            save_state_fn=fake_save,
        )

    assert _fake_scan.last_state_arg == {}  # always starts from empty, never a persisted state
    assert deals == [{"ticker": "ACME", "confident": True}]


def test_persists_the_resulting_state_via_save_state_fn():
    saved = {}

    def fake_save(state):
        saved["state"] = state

    with patch("profiles.profile_4.edgar_feed.scan_universe_for_new_deals", side_effect=_fake_scan):
        run_historical_backfill_scan(
            ["ACME"], cik_mapping={"ACME": 1}, name_mapping={"ACME": "Acme Corp"},
            save_state_fn=fake_save,
        )

    assert saved["state"] == {"ACME": "0001-26-000099"}


def test_never_touches_the_real_save_edgar_state_by_default_unless_asked():
    # save_state_fn defaults to the real save_edgar_state -- this test
    # just confirms the default parameter IS save_edgar_state (so a
    # caller who wants the real persistence gets it with no extra
    # argument), by checking the function's own default, not by
    # actually writing to disk.
    import inspect
    sig = inspect.signature(run_historical_backfill_scan)
    assert sig.parameters["save_state_fn"].default.__name__ == "save_edgar_state"


def test_threads_cik_and_name_mapping_through_when_provided():
    captured = {}

    def fake_scan(us_tickers, cik_mapping=None, state=None, name_mapping=None,
                  use_llm_fallback=True, llm_client=None, max_llm_calls=None):
        captured["cik_mapping"] = cik_mapping
        captured["name_mapping"] = name_mapping
        return [], {}

    with patch("profiles.profile_4.edgar_feed.scan_universe_for_new_deals", side_effect=fake_scan):
        run_historical_backfill_scan(
            ["ACME"], cik_mapping={"ACME": 42}, name_mapping={"ACME": "Acme Corp"},
            save_state_fn=lambda state: None,
        )

    assert captured["cik_mapping"] == {"ACME": 42}
    assert captured["name_mapping"] == {"ACME": "Acme Corp"}
