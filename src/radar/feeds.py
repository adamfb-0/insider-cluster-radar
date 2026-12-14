"""EDGAR daily form index and the live "latest filings" Atom feed."""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, date, datetime

FORM4_TYPES = ("4", "4/A")
_FORM = re.compile(r"^(\S+(?: \S+)*?)\s{2,}")


@dataclass(frozen=True)
class IndexEntry:
    form_type: str
    company: str
    cik: int
    date_filed: str  # YYYY-MM-DD
    filename: str  # edgar/data/{cik}/{accession}.txt
    accession: str

    @property
    def url(self) -> str:
        return f"https://www.sec.gov/Archives/{self.filename}"


def daily_index_url(day: date) -> str:
    qtr = (day.month - 1) // 3 + 1
    return (
        f"https://www.sec.gov/Archives/edgar/daily-index/{day.year}/QTR{qtr}/form.{day:%Y%m%d}.idx"
    )


def quarter_listing_url(year: int, qtr: int) -> str:
    return f"https://www.sec.gov/Archives/edgar/daily-index/{year}/QTR{qtr}/index.json"


def published_index_days(listing: dict) -> set[date]:
    """Days with a published form.YYYYMMDD.idx, from a quarter's index.json listing.
    (sec.gov answers 403, not 404, for a day without an index, e.g. a holiday.)"""
    days = set()
    for item in listing.get("directory", {}).get("item", []):
        m = re.fullmatch(r"form\.(\d{4})(\d{2})(\d{2})\.idx", item.get("name", ""))
        if m:
            days.add(date(int(m[1]), int(m[2]), int(m[3])))
    return days


def parse_form_index(text: str, forms: tuple[str, ...] = FORM4_TYPES) -> list[IndexEntry]:
    """Parse a form.YYYYMMDD.idx file. Returns one entry per accession (the index lists
    a filing once per filer: issuer and each reporting owner)."""
    lines = text.splitlines()
    try:
        start = next(i for i, ln in enumerate(lines) if ln.startswith("-----")) + 1
    except StopIteration:
        raise ValueError("not a form index: no dashed separator line") from None
    seen: dict[str, IndexEntry] = {}
    for line in lines[start:]:
        if not line.strip():
            continue
        m = _FORM.match(line)
        if not m or m.group(1) not in forms:
            continue
        parts = line.split()
        filename, filed, cik = parts[-1], parts[-2], parts[-3]
        company = line[m.end() :].rsplit(None, 3)[0].strip()
        accession = filename.rsplit("/", 1)[-1].removesuffix(".txt")
        if accession in seen:
            continue
        seen[accession] = IndexEntry(
            form_type=m.group(1),
            company=company,
            cik=int(cik),
            date_filed=f"{filed[:4]}-{filed[4:6]}-{filed[6:8]}",
            filename=filename,
            accession=accession,
        )
    return list(seen.values())


# ---------------------------------------------------------------- live Atom feed (M3)

FEED_URL = (
    "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&company=&dateb="
    "&owner=include&start={start}&count={count}&output=atom"
)
FEED_PAGE_SIZE = 100  # the maximum; count=200 is HTTP 400 (M0 findings)
_ATOM = "{http://www.w3.org/2005/Atom}"
_ACC = re.compile(r"accession-number=(\d{10}-\d{2}-\d{6})")
_HREF_CIK = re.compile(r"/edgar/data/(\d+)/")


def feed_url(start: int = 0, count: int = FEED_PAGE_SIZE) -> str:
    return FEED_URL.format(start=start, count=count)


@dataclass(frozen=True)
class FeedEntry:
    form_type: str
    accession: str
    cik: int  # the issuer's or a reporting owner's; both work in the .txt URL
    accepted_at: str  # UTC ISO 8601 (<updated> equals the acceptance time, M0 finding)
    title: str

    @property
    def url(self) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{self.cik}/{self.accession}.txt"


def parse_feed(
    data: bytes | str, forms: tuple[str, ...] = FORM4_TYPES
) -> tuple[list[FeedEntry], int]:
    """(Form 4/4A entries, one per accession in feed order; rows on the page). `type=4` is a
    prefix filter, so the category term must match exactly. Each filing appears once for the
    issuer and once per reporting owner; the first row wins."""
    root = ET.fromstring(data)
    rows = root.findall(f"{_ATOM}entry")
    seen: dict[str, FeedEntry] = {}
    for e in rows:
        cat = e.find(f"{_ATOM}category")
        form = cat.get("term", "") if cat is not None else ""
        if form not in forms:
            continue
        m = _ACC.search(e.findtext(f"{_ATOM}id") or "")
        link = e.find(f"{_ATOM}link")
        c = _HREF_CIK.search(link.get("href", "") if link is not None else "")
        updated = e.findtext(f"{_ATOM}updated") or ""
        if not (m and c and updated) or m[1] in seen:
            continue
        at = datetime.fromisoformat(updated).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        seen[m[1]] = FeedEntry(form, m[1], int(c[1]), at, (e.findtext(f"{_ATOM}title") or ""))
    return list(seen.values()), len(rows)
