"""
tests/test_edgar_feed_closing_date.py

Unit tests for profiles/profile_4/edgar_feed.py's extract_expected_close()
-- added 2026-12-16 alongside the function itself. Unlike the rest of
edgar_feed.py (network calls to SEC, or live-market price lookups via
core/price_cache.py), this function is pure and deterministic given a
filing_text string and a filing_date, so it's a much better fit for
real pytest assertions than tests/test_edgar_feed.py's live-scan
verification script -- kept as its own file rather than folded into
that one, same one-concern-per-file convention the rest of this tests/
folder already follows (test_profile3_sizing.py, test_profile3_sleeves.py,
etc.).

Run via: pytest tests/test_edgar_feed_closing_date.py (or just `pytest`
from src/, same as every other test here).
"""

from profiles.profile_4.edgar_feed import extract_expected_close, DEFAULT_DAYS_TO_CLOSE

FILING_DATE = "2027-01-15"


def test_full_date_extracted_confidently():
    text = "The Merger is expected to close on June 30, 2027, subject to customary closing conditions."
    result = extract_expected_close(text, FILING_DATE)
    assert result["expected_close_date"] == "2027-06-30"
    assert result["confident_close_date"] is True
    assert result["close_date_note"] == ""


def test_full_date_with_by_phrasing_and_no_comma():
    text = "The transaction is expected to be completed by July 4 2027."
    result = extract_expected_close(text, FILING_DATE)
    assert result["expected_close_date"] == "2027-07-04"
    assert result["confident_close_date"] is True


def test_month_year_falls_back_to_last_day_of_month():
    text = "The Merger is expected to be completed by June 2027."
    result = extract_expected_close(text, FILING_DATE)
    assert result["expected_close_date"] == "2027-06-30"  # last day of June
    assert result["confident_close_date"] is True


def test_month_year_handles_december_year_rollover():
    text = "Closing is expected to complete by December 2027."
    result = extract_expected_close(text, FILING_DATE)
    assert result["expected_close_date"] == "2027-12-31"
    assert result["confident_close_date"] is True


def test_quarter_mapped_to_quarter_end():
    text = "The Merger is expected to close in the second quarter of 2027."
    result = extract_expected_close(text, FILING_DATE)
    assert result["expected_close_date"] == "2027-06-30"
    assert result["confident_close_date"] is True


def test_fourth_quarter_mapped_to_year_end():
    text = "The transaction is expected to be completed in the fourth quarter of 2027."
    result = extract_expected_close(text, FILING_DATE)
    assert result["expected_close_date"] == "2027-12-31"
    assert result["confident_close_date"] is True


def test_half_year_mapped_to_half_end():
    text = "The Merger is expected to close in the first half of 2027."
    result = extract_expected_close(text, FILING_DATE)
    assert result["expected_close_date"] == "2027-06-30"
    assert result["confident_close_date"] is True


def test_most_specific_family_wins_over_vaguer_one_present_in_same_text():
    # Both a full date AND a quarter phrase appear -- the full-date family
    # is tried first and, finding exactly one match, returns immediately
    # without ever consulting the quarter pattern (which would disagree:
    # June 30 is Q2, not what's stated here as an illustrative distractor).
    text = (
        "The Merger is expected to close on June 30, 2027. "
        "Separately, the Company's fiscal year ends in the fourth quarter of 2027."
    )
    result = extract_expected_close(text, FILING_DATE)
    assert result["expected_close_date"] == "2027-06-30"
    assert result["confident_close_date"] is True


def test_same_date_stated_twice_is_not_treated_as_ambiguous():
    # Two different full-date phrasings resolving to the IDENTICAL date
    # should still count as one distinct match (deduplicated via a set),
    # not be flagged ambiguous just because two patterns both matched.
    text = (
        "The Merger is expected to close on June 30, 2027. "
        "The transaction is also expected to be completed on June 30, 2027."
    )
    result = extract_expected_close(text, FILING_DATE)
    assert result["expected_close_date"] == "2027-06-30"
    assert result["confident_close_date"] is True


def test_conflicting_full_dates_is_ambiguous_and_falls_back():
    text = (
        "The Merger is expected to close on June 30, 2027. "
        "In a later amendment, the Merger is now expected to be completed on August 15, 2027."
    )
    result = extract_expected_close(text, FILING_DATE)
    expected_fallback = "2027-05-31"  # 2027-01-15 + 136 days
    assert result["expected_close_date"] == expected_fallback
    assert result["confident_close_date"] is False
    assert "ambiguous" in result["close_date_note"]


def test_no_explicit_statement_falls_back_to_default_days():
    text = "On January 15, 2027, the Company entered into an Agreement and Plan of Merger with Acquirer Inc."
    result = extract_expected_close(text, FILING_DATE)
    expected_fallback = "2027-05-31"  # 2027-01-15 + 136 days
    assert result["expected_close_date"] == expected_fallback
    assert result["confident_close_date"] is False
    assert str(DEFAULT_DAYS_TO_CLOSE) in result["close_date_note"]
    assert "no explicit closing-date statement found" in result["close_date_note"]
