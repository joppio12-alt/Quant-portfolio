"""
tests/test_edgar_feed_followup_filings.py

Unit tests for profiles/profile_4/edgar_feed.py's _find_followup_filings(),
added 2026-12-16 alongside the follow-up-filing recovery feature (see that
module's docstring, "Follow-up-filing recovery" section, for why this
exists: only ~11% of detected merger 8-Ks parse confidently straight from
the announcement text, so a deal that doesn't is now also checked against
later DEFM14A / SC 14D9 / SC TO-T filings for the same ticker, which are
required to state consideration terms in much more precise language).

_find_followup_filings is pure (no network calls, no filesystem) -- same
reasoning as test_edgar_feed_closing_date.py for why this gets real pytest
coverage rather than only the live-scan verification script's informal
checks.

Run: pytest tests/test_edgar_feed_followup_filings.py
"""

from profiles.profile_4.edgar_feed import _find_followup_filings, FOLLOWUP_FORMS


def _filing(form, date, accession="0001-26-000001", doc="doc.htm"):
    return {"accessionNumber": accession, "filingDate": date, "form": form, "primaryDocument": doc}


def test_returns_empty_when_no_followup_forms_present():
    filings = [
        _filing("8-K", "2027-01-15"),
        _filing("10-Q", "2027-02-01"),
        _filing("4", "2027-02-10"),
    ]
    assert _find_followup_filings(filings, after_date="2027-01-15") == []


def test_finds_defm14a_after_the_8k_date():
    filings = [
        _filing("8-K", "2027-01-15"),
        _filing("DEFM14A", "2027-03-01"),
    ]
    result = _find_followup_filings(filings, after_date="2027-01-15")
    assert len(result) == 1
    assert result[0]["form"] == "DEFM14A"


def test_excludes_filings_on_or_before_the_8k_date():
    # A DEFM14A dated ON OR BEFORE the 8-K's own filing date isn't a
    # follow-up to this deal -- it's unrelated (or came first), and
    # strictly-after is what distinguishes "responds to this deal."
    filings = [
        _filing("DEFM14A", "2027-01-15"),  # same date as the 8-K -- excluded
        _filing("DEFM14A", "2026-12-01"),  # before the 8-K -- excluded
    ]
    assert _find_followup_filings(filings, after_date="2027-01-15") == []


def test_excludes_regular_annual_def14a_and_amendments():
    # DEF 14A (routine annual proxy) and amendment suffixes are
    # deliberately out of scope for now -- see FOLLOWUP_FORMS's own
    # comment for why.
    filings = [
        _filing("DEF 14A", "2027-03-01"),
        _filing("SC 14D9/A", "2027-03-05"),
    ]
    assert _find_followup_filings(filings, after_date="2027-01-15") == []


def test_finds_all_three_followup_form_types():
    filings = [
        _filing("DEFM14A", "2027-02-01"),
        _filing("SC 14D9", "2027-02-05"),
        _filing("SC TO-T", "2027-02-10"),
    ]
    result = _find_followup_filings(filings, after_date="2027-01-15")
    assert {f["form"] for f in result} == set(FOLLOWUP_FORMS)


def test_sorted_oldest_first():
    filings = [
        _filing("SC TO-T", "2027-03-01"),
        _filing("DEFM14A", "2027-02-01"),
        _filing("SC 14D9", "2027-02-20"),
    ]
    result = _find_followup_filings(filings, after_date="2027-01-15")
    assert [f["filingDate"] for f in result] == ["2027-02-01", "2027-02-20", "2027-03-01"]
