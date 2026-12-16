"""
tests/test_edgar_feed_deal_role.py

Unit tests for profiles/profile_4/edgar_feed.py's deal-role
classification, REBUILT 2026-12-16 the same day it was first added,
after its first version was caught producing wrong results on real
filings: a 2026-12-16 live scan's only 6 "target" classifications turned
out to be 6 real ACQUIRER-side deals, misread backwards (Okta/Auth0,
Vertex/Alpine Immune Sciences, Darden/Chuy's, Darden/Ruth's Hospitality,
Twilio's 2021 deal, Public Storage/NSA). The bug: the original version
assumed "the Company" always self-references the filer -- but plenty of
real merger 8-Ks instead name the filer directly (or as "Parent") and
define "the Company" as the TARGET (see edgar_feed.py's own "Deal-role
classification" comment block for the full writeup).

This version instead finds who OWNS the Merger Sub (always the
acquirer, by definition -- a Merger Sub is formed specifically by the
acquirer to carry out the transaction) and who is stated to MERGE WITH
AND INTO it (the target, being absorbed), resolving each past any of
THIS filing's own placeholder terms, then compares the resolved real
name against `ticker`'s own actual company name/ticker/acronym -- never
against a generic word alone. These tests use realistic sentence
structures (not full real filings) built from the ACTUAL companies
involved in the misclassified 2026-12-16 examples, specifically to
confirm those get the right answer this time.

All the functions here are pure (no network, no filesystem) -- same
reasoning as the other pure-function test files in this directory.

Run: pytest tests/test_edgar_feed_deal_role.py
"""

from profiles.profile_4.edgar_feed import (
    _classify_deal_role, _normalize_company_name, _company_acronym,
    _resolve_defined_terms, _name_refers_to_ticker, _sanity_check_terms,
)


# --- _normalize_company_name / _company_acronym ---

def test_normalize_strips_legal_suffix_and_punctuation():
    assert _normalize_company_name("Hewlett Packard Enterprise Company") == "hewlett packard enterprise"
    assert _normalize_company_name("Alpine Immune Sciences, Inc.") == "alpine immune sciences"


def test_acronym_matches_common_ticker_style():
    assert _company_acronym("Hewlett Packard Enterprise Company") == "HPE"
    assert _company_acronym("Intercontinental Exchange, Inc.") == "IE"  # not every acronym equals the ticker -- fine


# --- _resolve_defined_terms ---

def test_resolves_parent_and_company_placeholders():
    text = ('Vertex Pharmaceuticals Incorporated, a Massachusetts corporation ("Parent"), '
            'Adams Merger Sub, Inc., a Delaware corporation and a wholly owned subsidiary of Parent '
            '("Merger Sub"), and Alpine Immune Sciences, Inc., a Delaware corporation '
            '(the "Company"), entered into an Agreement and Plan of Merger.')
    terms = _resolve_defined_terms(text)
    assert terms["parent"] == "Vertex Pharmaceuticals Incorporated"
    assert terms["company"] == "Alpine Immune Sciences, Inc."
    assert terms["merger sub"] == "Adams Merger Sub, Inc."


# --- _name_refers_to_ticker ---

def test_matches_exact_ticker_symbol():
    assert _name_refers_to_ticker("HPE", "HPE", "Hewlett Packard Enterprise Company")


def test_matches_via_acronym():
    assert _name_refers_to_ticker("HPE", "HPQ", "Hewlett Packard Enterprise Company")  # ticker itself need not match


def test_matches_via_substring_of_real_name():
    assert _name_refers_to_ticker("ConocoPhillips", "COP", "ConocoPhillips")


def test_no_match_for_unrelated_name():
    assert not _name_refers_to_ticker("Auth0, Inc.", "OKTA", "Okta, Inc.")


def test_no_match_without_a_company_title():
    assert not _name_refers_to_ticker("Okta", "OKTA", "")


# --- _classify_deal_role: the real misclassified examples, fixed ---

def test_okta_acquiring_auth0_is_acquirer_not_target():
    # This exact structure (Okta names itself directly, defines Auth0 as
    # "the Company") is what fooled the first version of this classifier.
    text = ('On March 3, 2021, Okta, Inc. ("Okta") entered into an Agreement and Plan of Merger '
            '(the "Merger Agreement") with Ardbeg Merger Sub, Inc., a Delaware corporation and a '
            'direct, wholly owned subsidiary of Okta ("Merger Sub"), Auth0, Inc., a Delaware '
            'corporation (the "Company"), and Fortis Advisors LLC. Pursuant to the Merger '
            'Agreement, the Company will merge with and into Merger Sub, with Merger Sub '
            'continuing as the surviving entity.')
    assert _classify_deal_role(text, "OKTA", "Okta, Inc.") == "acquirer"


def test_vertex_acquiring_alpine_is_acquirer_not_target():
    text = ('Vertex Pharmaceuticals Incorporated, a Massachusetts corporation ("Parent"), Adams '
            'Merger Sub, Inc., a Delaware corporation and a wholly owned subsidiary of Parent '
            '("Merger Sub"), and Alpine Immune Sciences, Inc., a Delaware corporation (the '
            '"Company"), entered into an Agreement and Plan of Merger. The Company will merge '
            'with and into Merger Sub, with Merger Sub surviving as a wholly owned subsidiary '
            'of Parent.')
    assert _classify_deal_role(text, "VRTX", "Vertex Pharmaceuticals Incorporated") == "acquirer"


def test_darden_acquiring_chuys_is_acquirer_not_target():
    text = ('Darden Restaurants, Inc., a Florida corporation ("Parent"), entered into an '
            'Agreement and Plan of Merger among Parent, Cheetah Merger Sub Inc., a Delaware '
            'corporation and a wholly owned subsidiary of Parent ("Merger Sub"), and Chuy\'s '
            'Holdings, Inc., a Delaware corporation (the "Company"). The Company will merge with '
            'and into Merger Sub.')
    assert _classify_deal_role(text, "DRI", "Darden Restaurants, Inc.") == "acquirer"


def test_hpe_acquiring_juniper_is_still_acquirer():
    # Confirms the rebuild didn't regress the cases the original version
    # DID get right.
    text = ('On January 9, 2024, Hewlett Packard Enterprise Company ("HPE"), entered into a '
            'definitive Agreement and Plan of Merger, by and among Juniper Networks, Inc., a '
            'Delaware corporation ("Juniper"), HPE and Jasmine Acquisition Sub, Inc., a Delaware '
            'corporation and a wholly owned subsidiary of HPE ("Merger Sub"). Juniper will merge '
            'with and into Merger Sub, with Merger Sub continuing as the surviving entity.')
    assert _classify_deal_role(text, "HPE", "Hewlett Packard Enterprise Company") == "acquirer"


def test_target_side_classification_when_ticker_is_the_one_absorbed():
    # The genuine target-side case: ticker's own filing says ITS company
    # merges into a Merger Sub owned by someone else.
    text = ('Acme Target Corp, a Delaware corporation (the "Company"), entered into an Agreement '
            'and Plan of Merger with Big Acquirer Inc., a Delaware corporation ("Parent"), and '
            'Falcon Merger Sub, Inc., a Delaware corporation and a wholly owned subsidiary of '
            'Parent ("Merger Sub"). The Company will merge with and into Merger Sub, with Merger '
            'Sub continuing as the surviving entity and a wholly owned subsidiary of Parent.')
    assert _classify_deal_role(text, "ACME", "Acme Target Corp") == "target"


def test_reverse_triangular_merger_acquirer_side():
    # Regression test for the CVS Health / Oak Street Health 8-K (filed
    # 2023-02-08, accession 0000947871-23-000139), which the rebuilt
    # classifier first got wrong. This is a REVERSE-triangular merger:
    # Merger Sub merges INTO the target (Oak Street Health), which
    # survives as a subsidiary -- the opposite structure from the usual
    # forward-triangular case ("the Company" merges into Merger Sub).
    # Reconstructed from the real filing's own language, which also
    # surfaced two further bugs fixed alongside the reverse-triangular
    # handling itself: (1) "CVS Pharmacy, Inc. (\"Parent\"), a Rhode
    # Island corporation..." defines its term BEFORE the entity-type
    # descriptor, an ordering the original after-type-only defined-term
    # pattern couldn't match at all; (2) "wholly owned DIRECT subsidiary
    # of" (not just "wholly owned subsidiary of") wasn't matched by
    # MERGER_SUB_OWNER_PATTERN until it allowed an optional
    # direct/indirect qualifier.
    text = (
        'CVS Pharmacy, Inc. ("Parent"), a Rhode Island corporation and wholly owned '
        'direct subsidiary of CVS Health Corporation ("CVS Health"), entered into an '
        'Agreement and Plan of Merger (the "Merger Agreement"), dated as of February 8, '
        '2023, with Oak Street Health, Inc., a Delaware corporation (the "Company"), '
        'Halo Merger Sub Corp., a Delaware corporation and wholly owned direct '
        'subsidiary of Parent ("Merger Sub"), pursuant to which Merger Sub will merge '
        'with and into Oak Street Health, Inc. and Oak Street Health, Inc. will be the '
        'surviving corporation in the Merger and will continue as a wholly owned direct '
        'subsidiary of Parent (the "Merger").'
    )
    assert _classify_deal_role(text, "CVS", "CVS Health Corporation") == "acquirer"


def test_reverse_triangular_merger_target_side():
    # Same filing text, checked from the target's own perspective (not
    # a ticker in our universe for this real deal, but confirms the
    # object-of-"merge with and into" resolution works both ways).
    text = (
        'CVS Pharmacy, Inc. ("Parent"), a Rhode Island corporation and wholly owned '
        'direct subsidiary of CVS Health Corporation ("CVS Health"), entered into an '
        'Agreement and Plan of Merger (the "Merger Agreement"), dated as of February 8, '
        '2023, with Oak Street Health, Inc., a Delaware corporation (the "Company"), '
        'Halo Merger Sub Corp., a Delaware corporation and wholly owned direct '
        'subsidiary of Parent ("Merger Sub"), pursuant to which Merger Sub will merge '
        'with and into Oak Street Health, Inc. and Oak Street Health, Inc. will be the '
        'surviving corporation in the Merger and will continue as a wholly owned direct '
        'subsidiary of Parent (the "Merger").'
    )
    assert _classify_deal_role(text, "OSH", "Oak Street Health, Inc.") == "target"


def test_unknown_without_company_title():
    text = "Okta, Inc. entered into an Agreement and Plan of Merger with Auth0, Inc."
    assert _classify_deal_role(text, "OKTA", "") == "unknown"


def test_unknown_when_neither_side_resolves_to_ticker():
    # A filing describing an entirely different company's deal (e.g.
    # boilerplate referencing an unrelated past transaction) -- ticker
    # itself doesn't appear as either the Merger Sub's owner or the
    # merging-in subject.
    text = ('Acme Corp, a Delaware corporation ("Parent"), and Widget Inc., a Delaware '
            'corporation (the "Company"), entered into an Agreement and Plan of Merger. '
            'The Company will merge with and into Merger Sub, a wholly owned subsidiary '
            'of Parent.')
    assert _classify_deal_role(text, "ZZZZ", "Totally Unrelated Corp") == "unknown"


# --- _sanity_check_terms's deal_role handling (unchanged by the rebuild,
# re-verified here since it depends on the deal_role values above) ---

def test_acquirer_role_downgrades_cash_terms_without_price_lookup():
    terms = {
        "consideration_type": "cash", "cash_per_share": 40.0,
        "stock_exchange_ratio": None, "confident": True, "note": "",
    }
    result = _sanity_check_terms("HPE", "2024-01-10", terms, deal_role="acquirer")
    assert result["confident"] is False
    assert result["consideration_type"] == "unparsed"
    assert "deal_role=acquirer" in result["note"]
