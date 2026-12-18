"""
tests/test_spinoff_feed_llm_extraction.py

Unit tests for profiles/profile_4/spinoff_feed.py's LLM-assisted
extraction fallback, added 2026-12-18 (see that module's own
"LLM-assisted extraction fallback" section comment for why: a real
full-universe backfill, run AFTER two real regex bugs were found and
fixed, still only produced a confident ratio on ~12% of 169 detected
spin-off-related 8-Ks and confident on all three fields on ~4% -- the
same order of magnitude as the merger module's own pre-LLM rate).

Same no-real-API-calls discipline as tests/test_edgar_feed_llm_
extraction.py: every test either exercises a pure helper (snippet
building, response parsing, the gating function) or injects a fake
Anthropic client that returns a scripted response.

Run: pytest tests/test_spinoff_feed_llm_extraction.py
"""

import json

from profiles.profile_4 import spinoff_feed


# ---------------------------------------------------------------------
# _build_llm_spinoff_snippet
# ---------------------------------------------------------------------

def test_snippet_starts_near_the_spinoff_keyword():
    filler = "x" * 5000
    text = filler + "announced the planned spin-off of the subsidiary." + ("y" * 5000)
    snippet = spinoff_feed._build_llm_spinoff_snippet(text, max_chars=500)
    assert "spin-off" in snippet.lower()
    assert len(snippet) <= 500


def test_snippet_falls_back_to_start_of_text_when_keyword_absent():
    text = "This filing never mentions the relevant keyword at all. " * 100
    snippet = spinoff_feed._build_llm_spinoff_snippet(text, max_chars=200)
    assert snippet == text[:200]


def test_snippet_default_bound_is_the_module_constant():
    text = "z" * (spinoff_feed.LLM_SPINOFF_SNIPPET_CHARS * 3)
    snippet = spinoff_feed._build_llm_spinoff_snippet(text)
    assert len(snippet) <= spinoff_feed.LLM_SPINOFF_SNIPPET_CHARS


# ---------------------------------------------------------------------
# _parse_llm_spinoff_response
# ---------------------------------------------------------------------

def test_parses_well_formed_json_response():
    raw = json.dumps({
        "shares_received_per_held": 0.25, "record_date": "2026-06-15",
        "distribution_date": "2026-06-29", "confidence": "high",
    })
    parsed = spinoff_feed._parse_llm_spinoff_response(raw)
    assert parsed["shares_received_per_held"] == 0.25
    assert parsed["record_date"] == "2026-06-15"


def test_strips_markdown_code_fence_wrapping():
    raw = "```json\n" + json.dumps({
        "shares_received_per_held": None, "record_date": None,
        "distribution_date": None, "confidence": "low",
    }) + "\n```"
    parsed = spinoff_feed._parse_llm_spinoff_response(raw)
    assert parsed["confidence"] == "low"


def test_returns_none_on_invalid_json():
    assert spinoff_feed._parse_llm_spinoff_response("not json at all") is None


def test_returns_none_when_required_field_missing():
    # Missing "confidence" -- a response this malformed must never be
    # silently treated as a usable (if low-confidence) extraction.
    raw = json.dumps({
        "shares_received_per_held": 0.5, "record_date": "2026-01-01",
        "distribution_date": "2026-01-15",
    })
    assert spinoff_feed._parse_llm_spinoff_response(raw) is None


def test_returns_none_when_response_is_a_json_array_not_object():
    assert spinoff_feed._parse_llm_spinoff_response("[1, 2, 3]") is None


# ---------------------------------------------------------------------
# should_attempt_llm_extraction
# ---------------------------------------------------------------------

def test_skips_already_confident_ratio():
    terms = {"confident": True}
    assert spinoff_feed.should_attempt_llm_extraction("anything, record date here", terms) is False


def test_attempts_unconfident_ratio_even_with_no_substantive_keyword():
    # Deliberately broad, matching edgar_feed's own gate exactly -- see
    # should_attempt_llm_extraction's own docstring for why a narrower,
    # keyword-pre-filtered version was tried first and measured to be
    # worse: it screened out filings a human would guess are boilerplate
    # but that sometimes turn out substantive anyway, and the real cost
    # control is max_llm_calls plus the cheap/fast model, not a
    # hand-written keyword guess.
    terms = {"confident": False}
    text = "Mr. Smith previously served as an officer prior to the spin-off from Acme Corp in 2019."
    assert spinoff_feed.should_attempt_llm_extraction(text, terms) is True


def test_attempts_unconfident_ratio_with_record_date_phrase():
    terms = {"confident": False}
    text = "the board set October 24, 2016, as the record date for the distribution."
    assert spinoff_feed.should_attempt_llm_extraction(text, terms) is True


# ---------------------------------------------------------------------
# extract_spinoff_terms_via_llm -- with a fake client, no real API calls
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
    key being configured. Same shape as test_edgar_feed_llm_
    extraction.py's own fake client."""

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
        "shares_received_per_held": 0.3333, "record_date": "2016-10-24",
        "distribution_date": "2016-10-31", "confidence": "high",
    })
    client = _FakeAnthropicClient(response_text=fake_response)
    result = spinoff_feed.extract_spinoff_terms_via_llm(
        "spin-off filing text ...", "DOC", client=client,
    )
    assert result["confident"] is True
    assert result["shares_received_per_held"] == 0.3333
    assert result["record_date"] == "2016-10-24"
    assert result["terms_source"] == "llm_assisted"


def test_high_confidence_with_null_ratio_is_discarded_not_trusted():
    # Real bug found via the 2026-12-18 full-universe backfill: the
    # model sometimes returns {"shares_received_per_held": null, ...,
    # "confidence": "high"} -- directly contradicting its own prompt
    # instruction to report low confidence when unsure about ANY field.
    # Three real cases (EW, PNW, PPL) came back exactly this shape and,
    # before this fix, were passed on as confident: True with a None
    # ratio -- a contradiction that would poison any downstream sizing
    # logic trusting "confident" to mean "this number is usable".
    fake_response = json.dumps({
        "shares_received_per_held": None, "record_date": "2024-03-04",
        "distribution_date": None, "confidence": "high",
    })
    client = _FakeAnthropicClient(response_text=fake_response)
    result = spinoff_feed.extract_spinoff_terms_via_llm("some filing text", "PNW", client=client)
    assert result["confident"] is False
    assert result["shares_received_per_held"] is None
    assert "no usable ratio" in result["note"]


def test_high_confidence_with_zero_or_negative_ratio_is_discarded():
    fake_response = json.dumps({
        "shares_received_per_held": 0, "record_date": None,
        "distribution_date": None, "confidence": "high",
    })
    client = _FakeAnthropicClient(response_text=fake_response)
    result = spinoff_feed.extract_spinoff_terms_via_llm("some filing text", "ACME", client=client)
    assert result["confident"] is False


def test_low_confidence_response_is_not_marked_confident():
    fake_response = json.dumps({
        "shares_received_per_held": None, "record_date": None,
        "distribution_date": None, "confidence": "low",
    })
    client = _FakeAnthropicClient(response_text=fake_response)
    result = spinoff_feed.extract_spinoff_terms_via_llm("some filing text", "ACME", client=client)
    assert result["confident"] is False
    assert result["note"]


def test_api_error_comes_back_as_unconfident_never_raises():
    client = _FakeAnthropicClient(raise_exception=RuntimeError("connection reset"))
    result = spinoff_feed.extract_spinoff_terms_via_llm("some filing text", "ACME", client=client)
    assert result["confident"] is False
    assert "connection reset" in result["note"]
    assert result["terms_source"] == "llm_assisted"


def test_malformed_response_comes_back_as_unconfident_never_raises():
    client = _FakeAnthropicClient(response_text="this is not json")
    result = spinoff_feed.extract_spinoff_terms_via_llm("some filing text", "ACME", client=client)
    assert result["confident"] is False
    assert "not valid JSON" in result["note"]


def test_call_sends_a_bounded_snippet_not_the_whole_filing_text():
    huge_text = ("filler " * 5000) + "announced the planned spin-off" + ("more filler " * 5000)
    fake_response = json.dumps({
        "shares_received_per_held": 0.5, "record_date": None,
        "distribution_date": None, "confidence": "high",
    })
    client = _FakeAnthropicClient(response_text=fake_response)
    spinoff_feed.extract_spinoff_terms_via_llm(huge_text, "ACME", client=client)
    sent_prompt = client.last_call_kwargs["messages"][0]["content"]
    assert len(sent_prompt) < len(huge_text)


def test_client_construction_failure_comes_back_as_unconfident():
    original_import = __import__

    def _raising_import(name, *args, **kwargs):
        if name == "anthropic":
            raise ImportError("no module named anthropic")
        return original_import(name, *args, **kwargs)

    import builtins
    real_builtin_import = builtins.__import__
    builtins.__import__ = _raising_import
    try:
        result = spinoff_feed.extract_spinoff_terms_via_llm("some filing text", "ACME")
    finally:
        builtins.__import__ = real_builtin_import

    assert result["confident"] is False
    assert "could not initialize" in result["note"]


# ---------------------------------------------------------------------
# scan_ticker_for_new_spinoff_filings -- LLM fallback wiring (mocked)
# ---------------------------------------------------------------------

from unittest.mock import patch

_UNPARSED_BUT_SUBSTANTIVE_TEXT = (
    "On October 13, 2016, HCP Inc. issued a press release announcing a spin-off and set "
    "October 24, 2016, as the record date for the distribution. The distribution ratio will "
    "be announced at a later date."
)


def test_scan_calls_llm_when_ratio_unconfident_and_text_is_substantive():
    filings = [{"accessionNumber": "0001-new", "filingDate": "2016-10-13", "form": "8-K",
                "items": "8.01", "primaryDocument": "doc.htm"}]
    fake_llm_response = json.dumps({
        "shares_received_per_held": 0.2, "record_date": "2016-10-24",
        "distribution_date": None, "confidence": "high",
    })
    client = _FakeAnthropicClient(response_text=fake_llm_response)

    with patch("profiles.profile_4.spinoff_feed.get_recent_filings", return_value=filings), \
         patch("profiles.profile_4.spinoff_feed.fetch_filing_text", return_value=_UNPARSED_BUT_SUBSTANTIVE_TEXT):
        new_spinoffs, _ = spinoff_feed.scan_ticker_for_new_spinoff_filings(
            "DOC", 765880, {}, llm_client=client,
        )

    assert len(new_spinoffs) == 1
    assert new_spinoffs[0]["confident"] is True
    assert new_spinoffs[0]["shares_received_per_held"] == 0.2
    assert new_spinoffs[0]["terms_source"] == "llm_assisted"
    # The regex path's own confident record date (none here -- it's
    # ambiguous in this fixture) would be kept over the LLM's if it had
    # one; here the regex found nothing confident, so the LLM's date is
    # taken.
    assert new_spinoffs[0]["record_date"] == "2016-10-24"
    assert new_spinoffs[0]["confident_record_date"] is True


def test_scan_never_overwrites_a_regex_confirmed_date_with_llm_date():
    # Regex confidently finds the ratio AND the record date here --
    # should_attempt_llm_extraction's own gate means the LLM is never
    # even called in this case (ratio already confident), but this test
    # locks in that behavior explicitly rather than relying on the gate
    # test alone.
    text = (
        "In connection with the previously announced spin-off, Honeywell will distribute all of "
        "the issued and outstanding shares of Company common stock. Each Honeywell shareholder "
        "will receive one share of Company common stock for every two shares of Honeywell common "
        "stock they held as of the close of business on June 15, 2026 (the \"Record Date\")."
    )
    filings = [{"accessionNumber": "0002-new", "filingDate": "2026-06-14", "form": "8-K",
                "items": "8.01", "primaryDocument": "doc.htm"}]
    client = _FakeAnthropicClient(response_text=json.dumps({
        "shares_received_per_held": 999.0, "record_date": "1900-01-01",
        "distribution_date": "1900-01-01", "confidence": "high",
    }))

    with patch("profiles.profile_4.spinoff_feed.get_recent_filings", return_value=filings), \
         patch("profiles.profile_4.spinoff_feed.fetch_filing_text", return_value=text):
        new_spinoffs, _ = spinoff_feed.scan_ticker_for_new_spinoff_filings(
            "HON", 773840, {}, llm_client=client,
        )

    assert client.last_call_kwargs is None  # never even called
    assert new_spinoffs[0]["shares_received_per_held"] == 0.5
    assert new_spinoffs[0]["record_date"] == "2026-06-15"


def test_scan_respects_llm_calls_remaining_budget():
    filings = [{"accessionNumber": "0003-new", "filingDate": "2016-10-13", "form": "8-K",
                "items": "8.01", "primaryDocument": "doc.htm"}]
    client = _FakeAnthropicClient(response_text=json.dumps({
        "shares_received_per_held": 0.2, "record_date": None,
        "distribution_date": None, "confidence": "high",
    }))
    budget = [0]  # already exhausted

    with patch("profiles.profile_4.spinoff_feed.get_recent_filings", return_value=filings), \
         patch("profiles.profile_4.spinoff_feed.fetch_filing_text", return_value=_UNPARSED_BUT_SUBSTANTIVE_TEXT):
        new_spinoffs, _ = spinoff_feed.scan_ticker_for_new_spinoff_filings(
            "DOC", 765880, {}, llm_client=client, llm_calls_remaining=budget,
        )

    assert client.last_call_kwargs is None  # budget was 0, never called
    assert new_spinoffs[0]["confident"] is False  # falls back to the plain regex result
