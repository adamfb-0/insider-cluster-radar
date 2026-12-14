import pytest

from radar.form4 import ParseError, acceptance_to_utc, mentions_10b5_1, parse_submission
from tests.conftest import fixture_bytes


def test_acceptance_is_eastern_converted_to_utc():
    assert acceptance_to_utc("20261204215504") == "2026-12-05T02:55:04Z"  # EST, UTC-5
    assert acceptance_to_utc("20260715120000") == "2026-07-15T16:00:00Z"  # EDT, UTC-4


def test_plain_officer_purchase():
    f = parse_submission(fixture_bytes("p_officer_plain"))
    assert f.accession == "0001213900-26-126999"
    assert f.form_type == "4"
    assert f.issuer_cik == 1605888 and f.ticker == "CIRC"
    assert f.accepted_at == "2026-12-05T01:30:11Z" and f.filed_date == "2026-12-04"
    assert f.aff10b5_one is False
    (o,) = f.owners
    assert o.is_officer and o.officer_title
    (t,) = [t for t in f.transactions if t.code == "P"]
    assert (t.txn_date, t.shares, t.price, t.acq_disp) == ("2026-12-02", 30000, 0.4469, "A")
    assert t.value_usd == pytest.approx(13407.0)
    assert t.shares_after == 30000 and t.direct_indirect == "D"
    assert not t.is_10b5_1 and not t.price_is_weighted_avg and not t.price_from_footnote
    assert f.has_purchase


def test_joint_filing_lists_all_owners_lines_once():
    f = parse_submission(fixture_bytes("joint_p_ten_pct_owners_8"))
    assert len(f.owners) == 8
    assert all(o.is_ten_pct and not o.is_director and not o.is_officer for o in f.owners)
    assert len([t for t in f.transactions if t.code == "P"]) == 1


def test_joint_director_entities_and_weighted_average():
    f = parse_submission(fixture_bytes("joint_p_director_entities"))
    assert len(f.owners) == 4 and all(o.is_director for o in f.owners)
    ps = [t for t in f.transactions if t.code == "P"]
    assert len(ps) == 3 and all(t.price_is_weighted_avg for t in ps)


def test_amendment_fields():
    a = parse_submission(fixture_bytes("amend_4a_code_s_to_p"))
    o = parse_submission(fixture_bytes("amend_original_coded_s"))
    assert a.form_type == "4/A" and a.date_of_original_submission == "2026-12-02"
    assert o.filed_date == "2026-12-02"
    assert [t.code for t in a.transactions] == ["P", "P"]
    assert [t.code for t in o.transactions] == ["S", "S"]
    assert [(t.shares, t.price) for t in a.transactions] == [
        (t.shares, t.price) for t in o.transactions
    ]


def test_weighted_average_price_flag():
    f = parse_submission(fixture_bytes("p_weighted_avg_price_footnote"))
    (t,) = [t for t in f.transactions if t.code == "P"]
    assert t.price == 2.1019 and t.price_is_weighted_avg and not t.price_from_footnote


def test_price_missing_with_footnote_without_amount():
    f = parse_submission(fixture_bytes("p_price_missing_footnote_only"))
    (t,) = [t for t in f.transactions if t.code == "P"]
    assert t.price is None and t.value_usd is None and not t.price_from_footnote
    assert f.ticker == "N/A"


def test_10b5_1_checkbox_marks_purchase_lines():
    f = parse_submission(fixture_bytes("p_with_10b5_1_box_atlassian"))
    assert f.aff10b5_one is True
    ps = [t for t in f.transactions if t.code == "P"]
    assert len(ps) == 5 and all(t.is_10b5_1 and t.is_10b5_1_method == "checkbox" for t in ps)


def test_booleans_as_1_0():
    f = parse_submission(fixture_bytes("p_and_a_with_10b5_1_box"))  # uses <aff10b5One>true</...>
    assert f.aff10b5_one is True
    f2 = parse_submission(fixture_bytes("fpi_p_common_shares_cresud"))
    assert f2.aff10b5_one is False


def test_foreign_issuer_symbols():
    f = parse_submission(fixture_bytes("fpi_p_common_shares_cresud"))
    assert (f.ticker, f.foreign_ticker) == ("CRESY", "CRES")
    assert len([t for t in f.transactions if t.code == "P"]) == 4
    sony = parse_submission(fixture_bytes("fpi_sony_no_p"))
    assert sony.foreign_ticker == "6758" and not sony.has_purchase


def test_mixed_filing_box_applies_to_all_lines():
    f = parse_submission(fixture_bytes("sale_10b5_1_box_mixed_m_s"))
    assert {t.code for t in f.transactions} == {"M", "S"}
    assert all(t.is_10b5_1 for t in f.transactions)


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "This transaction was effected pursuant to a Rule 10b5-1 trading plan adopted on X.",
            True,
        ),
        (
            "Transactions made pursuant to a non-Rule 10b5-1 trading arrangement adopted on X.",
            False,
        ),
        ("The purchase was not made pursuant to a Rule 10b5-1 plan.", False),
        ("Shares acquired under a 10b5 1 plan", False),
        ("Purchased under a Rule 10b51 plan", True),
        ("", False),
        (None, False),
    ],
)
def test_mentions_10b5_1(text, expected):
    assert mentions_10b5_1(text) is expected


def test_garbage_raises_parse_error():
    with pytest.raises(ParseError):
        parse_submission(b"<SEC-HEADER>no acceptance</SEC-HEADER>")
    with pytest.raises(ParseError):
        parse_submission(
            b"<ACCEPTANCE-DATETIME>20261204215504\nACCESSION NUMBER: 1\n<XML>\n<broken</XML>"
        )
