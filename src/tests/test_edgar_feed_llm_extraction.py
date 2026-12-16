"""
tests/test_edgar_feed_llm_extraction.py

Unit tests for profiles/profile_4/edgar_feed.py's LLM-assisted extraction
fallback, added 2026-12-16 (see that module's own "LLM-assisted
extraction fallback" section comment, and
claude/profile-4-event-driven-research.md's matching engineering-log
entry, for why this was built: the free regex pipeline -- extract_deal_
terms() + _classify_deal_role() + follow-up-filing recovery -- was pushed
through three real bug classes and still only produced ~2 confident,
actionable deals out of 518 detected merger 8-Ks in a full-universe scan).

No real API calls are made anywhere in this file -- every test either
exercises a pure helper (snippet building, response parsing, the gating
function) or injects a FakeAnthropicClient that returns a scripted
response, mirroring how profiles/profile_3/reflection.py's own tests
(not shown here, but same project convention) avoid real network/API
cost for unit tests. This matters doubly here since the whole point of
this fallback is to be cheap to run for real -- the tests themselves
should cost literally nothing.

Run: pytest tests/test_edgar_feed_llm_extraction.py
"""

import json

from profiles.profile_4.edgar_feed import (
    _build_llm_extraction_snippet, _parse_llm_extraction_response,
    extract_deal_terms_via_llm, should_attempt_llm_extraction,
    LLM_EXTRACTION_SNIPPET_CHARS, MERGER_AGREEMENT_PHRASE,
)


# ---------------------------------------------------------------------
# _build_llm_extraction_snippet
# ---------------------------------------------------------------------

def test_snippet_starts_near_the_merger_agreement_phrase():
    filler = "x" * 5000
    text = filler + "Entry into an Agreement and Plan of Merger with the target." + ("y" * 5000)
    snippet = _build_llm_extraction_snippet(text, max_chars=500)
    assert MERGER_AGREEMENT_PHRASE.lower() not in filler.lower()  # sanity: phrase isn't in the filler itself
    assert "Agreement and Plan of Merger" in snippet
    # Should not include most of the 5000-char filler prefix -- this is
    # the whole point (bounding INPUT size, not just output size).
    assert len(snippet) <= 500


def test_snippet_falls_back_to_start_of_text_when_phrase_absent():
    text = "This filing never mentions the specific merger phrase at all. " * 100
    snippet = _build_llm_extraction_snippet(text, max_chars=200)
    assert snippet == text[:200]


def test_snippet_default_bound_is_the_module_constant():
    text = "z" * (LLM_EXTRACTION_SNIPPET_CHARS * 3)
    snippet = _build_llm_extraction_snippet(text)
    assert len(snippet) <= LLM_EXTRACTION_SNIPPET_CHARS


# ---------------------------------------------------------------------
# _parse_llm_extraction_response
# ---------------------------------------------------------------------

def test_parses_well_formed_json_response():
    raw = json.dumps({
        "deal_role": "target", "consideration_type": "stock",
        "cash_per_share": None, "stock_exchange_ratio": 1.75,
        "expected_close_date": "2027-02-01", "confidence": "high",
    })
    parsed = _parse_llm_extraction_response(raw)
    assert parsed["deal_role"] == "target"
    assert parsed["stock_exchange_ratio"] == 1.75


def test_strips_markdown_code_fence_wrapping():
    raw = "```json\n" + json.dumps({
        "deal_role": "acquirer", "consideration_type": "unknown",
        "cash_per_share": None, "stock_exchange_ratio": None,
        "expected_close_date": None, "confidence": "low",
    }) + "\n```"
    parsed = _parse_llm_extraction_response(raw)
    assert parsed["deal_role"] == "acquirer"


def test_returns_none_on_invalid_json():
    assert _parse_llm_extraction_response("not json at all") is None


def test_returns_none_when_required_field_missing():
    # Missing "confidence" -- a response this malformed must never be
    # silently treated as a usable (if low-confidence) extraction.
    raw = json.dumps({
        "deal_role": "target", "consideration_type": "cash",
        "cash_per_share": 40.0, "stock_exchange_ratio": None,
        "expected_close_date": "2027-01-01",
    })
    assert _parse_llm_extraction_response(raw) is None


def test_returns_none_when_response_is_a_json_array_not_object():
    assert _parse_llm_extraction_response("[1, 2, 3]") is None


# ---------------------------------------------------------------------
# should_attempt_llm_extraction
# ---------------------------------------------------------------------

def test_skips_already_confident_terms():
    terms = {"confident": True}
    assert should_attempt_llm_extraction("target", terms) is False
    assert should_attempt_llm_extraction("unknown", terms) is False


def test_skips_known_acquirer_side_even_if_unconfident():
    terms = {"confident": False}
    assert should_attempt_llm_extraction("acquirer", terms) is False


def test_attempts_unconfident_target_or_unknown_role():
    terms = {"confident": False}
    assert should_attempt_llm_extraction("target", terms) is True
    assert should_attempt_llm_extraction("unknown", terms) is True


# ---------------------------------------------------------------------
# extract_deal_terms_via_llm -- with a fake client, no real API calls
# ---------------------------------------------------------------------

class _FakeTextBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _FakeResponse:
    def __init__(self, text):
        self.content = [_FakeTextBlock(text)]


class _FakeAnthropicClient:
    """Scripted stand-in for anthropic.Anthropic() -- returns a fixed
    response (or raises a fixed exception) without ever touching the
    network, so these tests cost nothing and never depend on a real API
    key being configured."""

    def __init__(self, response_text=None, raise_exception=None):
        self._response_text = response_text
        self._raise_exception = raise_exception
        self.last_call_kwargs = None

        class _Messages:
            def __init__(self, outer):
                self._outer = outer

            def create(self, **kwargs):
                self._outer.last_call_kwargs = kwargs
                if self._outer._raise_exception is not None:
                    raise self._outer._raise_exception
                return _FakeResponse(self._outer._response_text)

        self.messages = _Messages(self)


def test_high_confidence_response_is_marked_confident():
    fake_response = json.dumps({
        "deal_role": "target", "consideration_type": "cash",
        "cash_per_share": 55.0, "stock_exchange_ratio": None,
        "expected_close_date": "2027-04-01", "confidence": "high",
    })
    client = _FakeAnthropicClient(response_text=fake_response)
    result = extract_deal_terms_via_llm(
        "Entry into an Agreement and Plan of Merger ...", "ACME", "Acme Corp", client=client,
    )
    assert result["confident"] is True
    assert result["deal_role"] == "target"
    assert result["cash_per_share"] == 55.0
    assert result["terms_source"] == "llm_assisted"


def test_low_confidence_response_is_not_marked_confident():
    fake_response = json.dumps({
        "deal_role": "unknown", "consideration_type": "unknown",
        "cash_per_share": None, "stock_exchange_ratio": None,
        "expected_close_date": None, "confidence": "low",
    })
    client = _FakeAnthropicClient(response_text=fake_response)
    result = extract_deal_terms_via_llm("some filing text", "ACME", "Acme Corp", client=client)
    assert result["confident"] is False
    assert result["note"]


def test_api_error_comes_back_as_unconfident_never_raises():
    client = _FakeAnthropicClient(raise_exception=RuntimeError("connection reset"))
    result = extract_deal_terms_via_llm("some filing text", "ACME", "Acme Corp", client=client)
    assert result["confident"] is False
    assert "connection reset" in result["note"]
    assert result["terms_source"] == "llm_assisted"


def test_malformed_response_comes_back_as_unconfident_never_raises():
    client = _FakeAnthropicClient(response_text="this is not json")
    result = extract_deal_terms_via_llm("some filing text", "ACME", "Acme Corp", client=client)
    assert result["confident"] is False
    assert "not valid JSON" in result["note"]


def test_call_sends_a_bounded_snippet_not_the_whole_filing_text():
    # The whole point of _build_llm_extraction_snippet -- confirm the
    # actual API call (well, fake-API call) receives the bounded
    # snippet, not the full filing text, since that's the real cost
    # control, not just a documented intention.
    huge_text = ("filler " * 5000) + "Agreement and Plan of Merger" + ("more filler " * 5000)
    fake_response = json.dumps({
        "deal_role": "target", "consideration_type": "cash",
        "cash_per_share": 10.0, "stock_exchange_ratio": None,
        "expected_close_date": None, "confidence": "high",
    })
    client = _FakeAnthropicClient(response_text=fake_response)
    extract_deal_terms_via_llm(huge_text, "ACME", "Acme Corp", client=client)
    sent_prompt = client.last_call_kwargs["messages"][0]["content"]
    assert len(sent_prompt) < len(huge_text)


def test_client_construction_failure_comes_back_as_unconfident():
    # client=None with no anthropic package / API key available should
    # never raise -- it should come back as a clean, explained failure.
    import profiles.profile_4.edgar_feed as edgar_feed

    original_import = __import__

    def _raising_import(name, *args, **kwargs):
        if name == "anthropic":
            raise ImportError("no module named anthropic")
        return original_import(name, *args, **kwargs)

    import builtins
    real_builtin_import = builtins.__import__
    builtins.__import__ = _raising_import
    try:
        result = edgar_feed.extract_deal_terms_via_llm("some filing text", "ACME", "Acme Corp")
    finally:
        builtins.__import__ = real_builtin_import

    assert result["confident"] is False
    assert "could not initialize" in result["note"]
