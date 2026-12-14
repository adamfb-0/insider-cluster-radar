import json

import httpx

from radar.issuers import (
    classify_forms,
    ensure_issuer_data,
    refresh_ticker_map,
    shares_at,
)
from radar.sec_client import SecClient


def client_for(routes: dict):
    def handler(req):
        body = routes.get(str(req.url))
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, content=json.dumps(body).encode())

    return SecClient(
        user_agent="Test test@example.com",
        transport=httpx.MockTransport(handler),
        sleep=lambda s: None,
    )


def test_classify_forms():
    assert classify_forms(["4", "10-K", "10-Q"]) == (False, False)
    assert classify_forms(["6-K", "20-F", "4"]) == (True, False)
    assert classify_forms(["40-F"]) == (True, False)
    assert classify_forms(["N-CSR", "N-2", "4"]) == (False, True)
    assert classify_forms(["N-2", "10-K"]) == (False, False)  # files 10-K: operating


def test_ticker_map_first_listing_wins(conn, cfg):
    c = client_for(
        {
            "https://www.sec.gov/files/company_tickers_exchange.json": {
                "fields": ["cik", "name", "ticker", "exchange"],
                "data": [
                    [1, "Acme", "ACME", "Nasdaq"],
                    [1, "Acme", "ACME-WT", "Nasdaq"],
                    [2, "Beta", "BETA", None],
                ],
            }
        }
    )
    assert refresh_ticker_map(conn, c, cfg) == 2
    row = conn.execute("SELECT ticker, in_ticker_map FROM issuers WHERE cik=1").fetchone()
    assert tuple(row) == ("ACME", 1)
    assert refresh_ticker_map(conn, c, cfg) is None  # fresh: skipped


def test_company_record_and_shares(conn, cfg):
    base = "https://data.sec.gov"
    c = client_for(
        {
            f"{base}/submissions/CIK0000000042.json": {
                "name": "Foreign Co",
                "sic": "3711",
                "sicDescription": "Motor Vehicles",
                "category": "Large accelerated filer<br>Well-known",
                "exchanges": ["NYSE", None],
                "filings": {"recent": {"form": ["6-K", "20-F", "4"]}},
            },
            f"{base}/api/xbrl/companyconcept/CIK0000000042/ifrs-full/NumberOfSharesOutstanding.json": {
                "units": {
                    "shares": [
                        {
                            "end": "2025-12-31",
                            "val": 6_000_000,
                            "filed": "2026-04-01",
                            "accn": "a1",
                            "form": "20-F",
                        },
                    ]
                }
            },
        }
    )
    counts = ensure_issuer_data(conn, c, cfg, {42})
    assert counts["company_records"] == 1 and counts["shares_fetched"] == 1
    row = conn.execute("SELECT * FROM issuers WHERE cik=42").fetchone()
    assert row["is_foreign_private_issuer"] == 1 and row["is_fund"] == 0
    assert row["exchange"] == "NYSE"
    assert row["filer_category"] == "Large accelerated filer; Well-known"
    value, note = shares_at(conn, 42, "2026-11-10T21:00:00Z", cfg)
    assert value == 6_000_000 and "NumberOfSharesOutstanding" in note
    assert shares_at(conn, 42, "2026-03-01T00:00:00Z", cfg) == (
        None,
        "unknown: no XBRL share count",
    )
    # cached: no new requests
    before = c.requests
    ensure_issuer_data(conn, c, cfg, {42})
    assert c.requests == before
