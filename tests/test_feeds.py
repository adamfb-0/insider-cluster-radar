from datetime import date

from radar.feeds import daily_index_url, parse_form_index
from tests.conftest import FIXTURES


def test_daily_index_url_quarter():
    assert daily_index_url(date(2026, 12, 4)).endswith("/2026/QTR4/form.20261204.idx")
    assert "/2026/QTR1/form.20260331.idx" in daily_index_url(date(2026, 3, 31))


def test_parse_form_index_dedupes_and_filters():
    text = (FIXTURES / "form.20261204.sample.idx").read_text(encoding="latin-1")
    entries = parse_form_index(text)
    assert {e.form_type for e in entries} == {"4", "4/A"}
    accs = [e.accession for e in entries]
    assert len(accs) == len(set(accs))
    amend_lines = [ln for ln in text.splitlines() if ln.startswith("4/A ")]
    amend = [e for e in entries if e.form_type == "4/A"]
    assert len(amend_lines) == 2  # issuer line + owner line
    assert (
        len(amend)
        == len({ln.split()[-1].rsplit("/", 1)[-1] for ln in amend_lines})
        < len(amend_lines)
    )
    e = next(x for x in entries if x.accession == "0001104659-26-134843")
    assert e.company == "GMR Solutions Inc." and e.cik == 1898718
    assert e.date_filed == "2026-12-04"
    assert e.url == "https://www.sec.gov/Archives/edgar/data/1898718/0001104659-26-134843.txt"
    aes = next(x for x in entries if x.company == "AES CORP")
    assert aes.cik == 874761
