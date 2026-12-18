"""
tests/test_spinoff_feed.py

Unit tests for profiles/profile_4/spinoff_feed.py. Fixtures are built
from (or closely modeled on) real, verbatim SEC 8-K text: ADP's 2014
CDK Global spin-off and Honeywell's 2026 Honeywell Aerospace spin-off,
both read directly off EDGAR before this module was written. Marriott's
2011 Marriott Vacations spin-off is used for the "detected but no terms
in the body" case, since that's exactly what its real 8-K does (the
actual ratio/dates were only in an un-fetched Exhibit 99).

No network calls anywhere in this file -- scan-level tests mock
get_recent_filings/fetch_filing_text, same pattern as
tests/test_edgar_feed_backfill.py uses for scan_universe_for_new_deals.
"""

from unittest.mock import patch

from profiles.profile_4 import spinoff_feed


# ---------------------------------------------------------------------
# extract_ratio
# ---------------------------------------------------------------------

def test_ratio_word_numbers_adp_style():
    text = (
        "the Registrant announced that its Board of Directors has approved the share "
        "distribution ratio for the spin-off of CDK Global, Inc. (\"CDK Global\"). Under "
        "the distribution ratio, each holder will receive one share of CDK Global common "
        "stock for every three shares of the Registrant's common stock they hold."
    )
    result = spinoff_feed.extract_ratio(text)
    assert result["confident"] is True
    assert abs(result["shares_received_per_held"] - (1 / 3)) < 1e-6
    assert "CDK Global" in result["spinco_name_raw"]
    assert "Registrant" in result["parent_name_raw"]


def test_ratio_word_numbers_honeywell_style():
    text = (
        "Honeywell will distribute all of the issued and outstanding shares of Company "
        "common stock to the holders of record. Each Honeywell shareholder will receive "
        "one share of Company common stock for every two shares of Honeywell common stock "
        "they held as of the close of business on June 15, 2026, the record date for the "
        "distribution."
    )
    result = spinoff_feed.extract_ratio(text)
    assert result["confident"] is True
    assert result["shares_received_per_held"] == 0.5


def test_ratio_digit_form_also_matches():
    text = "holders will receive 0.25 shares of SpinCo common stock for every 1 shares of Parent common stock."
    result = spinoff_feed.extract_ratio(text)
    assert result["confident"] is True
    assert result["shares_received_per_held"] == 0.25


def test_ratio_absent_from_body_is_unconfident_not_a_crash():
    # Real Marriott Vacations 2011 8-K: announces the spin-off, says the
    # Board "set the distribution ratio, record date, and distribution
    # date for the spin-off," but states none of the actual values in
    # the 8-K body itself (they were only in an exhibit).
    text = (
        "the Board of Directors approved the spin-off of its wholly owned subsidiary, "
        "Marriott Vacations Worldwide Corporation, through the distribution of shares of "
        "Marriott International common stock. The Board also set the distribution ratio, "
        "record date, and distribution date for the spin-off."
    )
    result = spinoff_feed.extract_ratio(text)
    assert result["confident"] is False
    assert result["shares_received_per_held"] is None
    assert "no recognized" in result["note"]


def test_ratio_possessive_apostrophe_s_form_matches():
    # Real Illumina/GRAIL spin-off COMPLETION 8-K (2024-06-24, fetched
    # off EDGAR) -- a different filing for a deal already confirmed
    # confident (1/6) from its own 2024-06-03 announcement filing, but
    # phrased with a possessive "'s" (HTML entity &#8217;s, exactly as
    # _strip_html leaves it, not decoded) directly against "common
    # stock" instead of "<Name> common stock". This previously failed
    # to match at all -- the un-possessed pattern can't bridge the
    # entity's '#'/digits characters -- silently losing an
    # already-known-correct ratio on a second, independent filing.
    text = (
        "The distribution was made in the amount of one share of GRAIL&#8217;s common stock for every six "
        "shares of the Company&#8217;s common stock (the &#8220;Distribution&#8221;) owned by the Company&#8217;s "
        "stockholders."
    )
    result = spinoff_feed.extract_ratio(text)
    assert result["confident"] is True
    assert abs(result["shares_received_per_held"] - (1 / 6)) < 1e-6
    assert "GRAIL" in result["spinco_name_raw"]


def test_ratio_ambiguous_when_two_different_ratios_found():
    text = (
        "holders will receive one share of SpinCo common stock for every three shares of "
        "Parent common stock. An earlier release had stated one share of SpinCo common "
        "stock for every four shares of Parent common stock, which has since been corrected."
    )
    result = spinoff_feed.extract_ratio(text)
    assert result["confident"] is False
    assert "ambiguous" in result["note"]


def test_ratio_same_value_restated_twice_still_confident():
    text = (
        "holders will receive one share of SpinCo common stock for every three shares of "
        "Parent common stock. As a reminder, holders will receive one share of SpinCo "
        "common stock for every three shares of Parent common stock on the distribution date."
    )
    result = spinoff_feed.extract_ratio(text)
    assert result["confident"] is True
    assert abs(result["shares_received_per_held"] - (1 / 3)) < 1e-6


# ---------------------------------------------------------------------
# extract_spinoff_dates
# ---------------------------------------------------------------------

def test_dates_honeywell_style_both_confident():
    # Realistic spacing: in the real filing, the record-date sentence and
    # the distribution-date sentence sit in different paragraphs, well
    # over DATE_PROXIMITY_WINDOW characters apart -- padded here so this
    # fixture doesn't let the two dates bleed into each other's window
    # (a problem only this compressed test string creates, not real
    # filings, which run many paragraphs between the two mentions).
    text = (
        "they held as of the close of business on June 15, 2026, the record date for the "
        "distribution." + (" " * 200) +
        "Honeywell will distribute all of the issued and outstanding shares "
        "at 12:01 a.m. on June 29, 2026 (the \"Distribution Date\")."
    )
    result = spinoff_feed.extract_spinoff_dates(text)
    assert result["confident_record_date"] is True
    assert result["record_date"] == "2026-06-15"
    assert result["confident_distribution_date"] is True
    assert result["distribution_date"] == "2026-06-29"


def test_dates_record_date_phrase_with_no_nearby_date_is_unconfident():
    # Mirrors the real ADP filing: "the record date for the distribution"
    # appears as its own phrase with no date directly attached (the date
    # was stated elsewhere, attached to "shareholders of record" instead,
    # which this function deliberately does NOT treat as equivalent --
    # see module docstring on not forcing looser phrasing matches).
    text = (
        "The Registrant's shareholders of record after the market close on September 24, "
        "2014 will be entitled to receive the distribution. "
        + ("filler text " * 40) +
        "the record date for the distribution has now passed."
    )
    result = spinoff_feed.extract_spinoff_dates(text)
    assert result["confident_record_date"] is False
    assert result["record_date"] is None


def test_dates_distribution_date_adp_style_confident():
    text = "after the market close on the distribution date of September 30, 2014, the separation will be complete."
    result = spinoff_feed.extract_spinoff_dates(text)
    assert result["confident_distribution_date"] is True
    assert result["distribution_date"] == "2014-09-30"


def test_dates_ambiguous_when_two_different_dates_near_phrase():
    text = (
        "the record date for the distribution was initially set as June 1, 2026 but was "
        "later changed; the record date for the distribution is now June 15, 2026."
    )
    result = spinoff_feed.extract_spinoff_dates(text)
    assert result["confident_record_date"] is False
    assert "ambiguous" in result["date_note"]


def test_dates_real_honeywell_defined_term_tags_resolve_adjacent_dates():
    # Modeled on the REAL Honeywell Aerospace 8-K, fetched and read
    # directly off EDGAR (not the earlier hand-built "Honeywell style"
    # fixture above, which used a looser phrasing that doesn't actually
    # occur in the real filing for the record date). HTML-entity curly
    # quotes included deliberately, since fetch_filing_text's _strip_html
    # does not decode them -- this is literally what the extraction
    # functions see in production. Before _dates_with_defined_term_label
    # was added, this exact shape made BOTH dates ambiguous: the two
    # sentences sit well within DATE_PROXIMITY_WINDOW of each other, so
    # the old proximity-only search found two candidate dates near each
    # phrase instead of resolving each via its own tag.
    text = (
        "they held as of the close of business on June 15, 2026 (the &#8220; Record Date &#8221;). "
        "The Distribution will be effective as of 12:01 a.m. (New York City time) on June 29, 2026 "
        "(the &#8220; Distribution Date &#8221;)."
    )
    result = spinoff_feed.extract_spinoff_dates(text)
    assert result["confident_record_date"] is True
    assert result["record_date"] == "2026-06-15"
    assert result["confident_distribution_date"] is True
    assert result["distribution_date"] == "2026-06-29"
    assert result["date_note"] == ""


def test_dates_one_field_ambiguous_does_not_block_the_other():
    text = (
        "the record date for the distribution was June 1, 2026 and also June 15, 2026 "
        "depending on which release you read." + (" " * 200) +
        "Separately, the distribution date of June 29, 2026 "
        "was never in question."
    )
    result = spinoff_feed.extract_spinoff_dates(text)
    assert result["confident_record_date"] is False
    assert result["confident_distribution_date"] is True
    assert result["distribution_date"] == "2026-06-29"


# ---------------------------------------------------------------------
# extract_spinoff_terms (combined shape)
# ---------------------------------------------------------------------

def test_extract_spinoff_terms_combines_both_without_crashing_on_empty_text():
    result = spinoff_feed.extract_spinoff_terms("")
    assert result["confident"] is False
    assert result["confident_record_date"] is False
    assert result["confident_distribution_date"] is False


# ---------------------------------------------------------------------
# scan_ticker_for_new_spinoff_filings (mocked network)
# ---------------------------------------------------------------------

_HONEYWELL_LIKE_TEXT = (
    "Honeywell today announced the completion of the spin-off of Honeywell Aerospace. "
    "Each Honeywell shareholder received one share of Company common stock for every two "
    "shares of Honeywell common stock they held as of the close of business on June 15, "
    "2026, the record date for the distribution, which was completed on June 29, 2026 "
    "(the \"Distribution Date\")."
)


def test_scan_ticker_detects_item_8_01_with_spinoff_keyword():
    filings = [
        {"accessionNumber": "0001-new", "filingDate": "2026-06-14", "form": "8-K",
         "items": "8.01,9.01", "primaryDocument": "doc.htm"},
    ]
    with patch("profiles.profile_4.spinoff_feed.get_recent_filings", return_value=filings), \
         patch("profiles.profile_4.spinoff_feed.fetch_filing_text", return_value=_HONEYWELL_LIKE_TEXT):
        new_spinoffs, state = spinoff_feed.scan_ticker_for_new_spinoff_filings("HON", 773840, {})

    assert len(new_spinoffs) == 1
    assert new_spinoffs[0]["confident"] is True
    assert new_spinoffs[0]["shares_received_per_held"] == 0.5
    assert state["HON"] == "0001-new"


def test_scan_ticker_skips_item_8_01_without_spinoff_keyword():
    filings = [
        {"accessionNumber": "0002-new", "filingDate": "2026-06-14", "form": "8-K",
         "items": "8.01", "primaryDocument": "doc.htm"},
    ]
    with patch("profiles.profile_4.spinoff_feed.get_recent_filings", return_value=filings), \
         patch("profiles.profile_4.spinoff_feed.fetch_filing_text",
               return_value="the company announced an unrelated executive appointment."):
        new_spinoffs, state = spinoff_feed.scan_ticker_for_new_spinoff_filings("XYZ", 123, {})

    assert new_spinoffs == []
    # State still advances past this filing even though it wasn't a
    # spin-off -- it's been seen and shouldn't be re-fetched next cycle.
    assert state["XYZ"] == "0002-new"


def test_scan_ticker_skips_filings_without_item_8_01():
    filings = [
        {"accessionNumber": "0003-new", "filingDate": "2026-06-14", "form": "8-K",
         "items": "1.01", "primaryDocument": "doc.htm"},
    ]
    with patch("profiles.profile_4.spinoff_feed.get_recent_filings", return_value=filings), \
         patch("profiles.profile_4.spinoff_feed.fetch_filing_text") as mock_fetch:
        new_spinoffs, state = spinoff_feed.scan_ticker_for_new_spinoff_filings("ABC", 456, {})

    assert new_spinoffs == []
    mock_fetch.assert_not_called()  # never even fetched the text -- item filter applied first


def test_scan_ticker_only_scans_filings_newer_than_last_seen():
    filings = [
        {"accessionNumber": "0005-newest", "filingDate": "2026-06-20", "form": "8-K",
         "items": "8.01", "primaryDocument": "doc.htm"},
        {"accessionNumber": "0004-already-seen", "filingDate": "2026-06-10", "form": "8-K",
         "items": "8.01", "primaryDocument": "doc.htm"},
    ]
    with patch("profiles.profile_4.spinoff_feed.get_recent_filings", return_value=filings), \
         patch("profiles.profile_4.spinoff_feed.fetch_filing_text",
               return_value="this filing discusses an unrelated restructuring and officer appointment.") as mock_fetch:
        new_spinoffs, state = spinoff_feed.scan_ticker_for_new_spinoff_filings(
            "HON", 773840, {"HON": "0004-already-seen"},
        )

    assert mock_fetch.call_count == 1  # only the newest filing was fetched
    assert state["HON"] == "0005-newest"


# ---------------------------------------------------------------------
# run_historical_backfill_scan
# ---------------------------------------------------------------------

def test_run_historical_backfill_scan_passes_empty_state_and_persists_result():
    fake_spinoffs = [{"ticker": "HON", "confident": True}]
    fake_final_state = {"HON": "0001-new"}
    saved = {}

    def fake_save(state):
        saved.update(state)

    with patch("profiles.profile_4.spinoff_feed.scan_universe_for_new_spinoffs",
               return_value=(fake_spinoffs, fake_final_state)) as mock_scan:
        result = spinoff_feed.run_historical_backfill_scan(["HON"], cik_mapping={"HON": 773840},
                                                            save_state_fn=fake_save)

    assert result == fake_spinoffs
    assert saved == fake_final_state
    _, kwargs = mock_scan.call_args
    assert kwargs["state"] == {}  # the whole point: a full historical rescan, not incremental
