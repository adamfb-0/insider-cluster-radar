"""Parse an EDGAR full submission file (.txt) for Form 4 / 4/A.

Field paths and quirks are documented in docs/findings.md (M0).
"""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

ET_ZONE = ZoneInfo("America/New_York")

_10B51 = re.compile(r"10b5-?1", re.IGNORECASE)
_10B51_NEGATED = re.compile(
    r"non[-\s]?(?:rule\s*)?10b5-?1"
    r"|not\s+(?:made\s+|effected\s+|executed\s+|entered\s+into\s+)?(?:pursuant\s+to|under|in\s+accordance\s+with)"
    r"\s+(?:a\s+|any\s+)?(?:rule\s+)?10b5-?1",
    re.IGNORECASE,
)
_WEIGHTED = re.compile(r"weighted[-\s]average", re.IGNORECASE)


# Sale lines (code S) that are not discretionary open-market sales (M5 Part A, STATUS.md).
# Checked against the 2019 Q2 and 2024 Q2 data sets. The first match in this order wins.
def _gap(n: int) -> str:
    """Up to n words between two terms."""
    return r"\W+(?:\S+\s+){0," + str(n) + "}?"


# "tax" but not "tax planning" / "tax and estate planning" (a discretionary reason).
_TAX = r"\b(?:tax(?:es)?|withholding)\b(?!\s+(?:and\s+estate\s+)?planning)"
SALE_NOTES = (
    ("sell_to_cover", re.compile(
        r"\bsell[-\s]to[-\s]cover\b|\bnon-?discretionary\b|not\s+(?:represent\s+)?a\s+discretionary"
        r"|\b(?:cover|satisf\w*|pay|fund|meet)\b" + _gap(8) + _TAX
        + r"|\b(?:sold|sale|sell)\b" + _gap(10) + _TAX,
        re.IGNORECASE)),
    ("forced", re.compile(
        r"margin\s+call|foreclos\w*|without\s+(?:the\s+)?(?:instruction|knowledge|consent)"
        r"|forced\s+sale|repay\w*\s+(?:of\s+)?(?:a\s+|the\s+)?(?:term\s+|margin\s+)?loan"
        r"|pledged\s+as\s+collateral",
        re.IGNORECASE)),
    ("non_market", re.compile(
        r"\bto\s+the\s+underwriters\b|underwriting\s+agreement|greenshoe|over-?allotment"
        r"|secondary\s+(?:public\s+)?offering|tender\s+offer|exchange\s+offer"
        r"|\b(?:sold|sale|tendered)\b" + _gap(12) + r"(?:in|into|pursuant\s+to)\s+(?:the\s+|an?\s+)?"
        r"(?:issuer.s\s+|company.s\s+)?(?:initial\s+|registered\s+|underwritten\s+)?"
        r"(?:public\s+offering|ipo)\b"
        r"|repurchased\s+by\s+the\s+(?:issuer|company)|\b(?:sold|sale)\b(?:\s+of\s+shares)?"
        r"(?:\s+back)?\s+to\s+the\s+(?:issuer|company)\b"
        r"|privately\s+negotiated\s+(?:share\s+)?(?:re)?purchase\s+by",
        re.IGNORECASE)),
)  # fmt: skip


def sale_note(text: str | None) -> str | None:
    """Why a sale line is not a discretionary open-market sale, from its footnotes and the
    filing's remarks: sell_to_cover, forced or non_market; None = discretionary as far as the
    text shows."""
    if not text:
        return None
    return next((name for name, rx in SALE_NOTES if rx.search(text)), None)


_DOLLAR = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")


class ParseError(Exception):
    pass


@dataclass
class Owner:
    cik: int
    name: str
    is_director: bool
    is_officer: bool
    officer_title: str | None
    is_ten_pct: bool
    is_other: bool
    other_text: str | None


@dataclass
class Transaction:
    line_no: int
    security_title: str | None
    txn_date: str | None
    code: str | None
    acq_disp: str | None
    shares: float | None
    price: float | None
    value_usd: float | None
    shares_after: float | None
    direct_indirect: str | None
    is_10b5_1: bool
    is_10b5_1_method: str | None  # checkbox | footnote | None
    price_from_footnote: bool
    price_is_weighted_avg: bool
    footnote_ids: list[str] = field(default_factory=list)
    sale_note: str | None = None  # code S only: sell_to_cover | forced | non_market


@dataclass
class Filing:
    accession: str
    form_type: str
    accepted_at: str  # UTC, ISO 8601 with Z
    filed_date: str | None
    period_of_report: str | None
    date_of_original_submission: str | None
    issuer_cik: int
    issuer_name: str | None
    ticker: str | None
    foreign_ticker: str | None
    aff10b5_one: bool | None
    owners: list[Owner]
    transactions: list[Transaction]
    footnotes: dict[str, str]
    remarks: str | None
    xml: bytes = b""  # empty for data set filings (history.py)
    accepted_at_method: str = "acceptance"  # acceptance | filing_date_2200

    @property
    def has_purchase(self) -> bool:
        return any(t.code == "P" for t in self.transactions)


def mentions_10b5_1(text: str | None) -> bool:
    """True if the text affirmatively says Rule 10b5-1 applies ('non-Rule 10b5-1' does not)."""
    if not text:
        return False
    return bool(_10B51.search(_10B51_NEGATED.sub(" ", text)))


def acceptance_to_utc(value: str) -> str:
    """EDGAR ACCEPTANCE-DATETIME (YYYYMMDDHHMMSS, US Eastern) -> UTC ISO 8601."""
    local = datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=ET_ZONE)
    return local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(e: ET.Element | None, path: str) -> str | None:
    if e is None:
        return None
    x = e.find(path)
    if x is None or x.text is None:
        return None
    s = x.text.strip()
    return s or None


def _bool(e: ET.Element, path: str) -> bool:
    return (_text(e, path) or "").lower() in ("1", "true")


def _num(s: str | None) -> float | None:
    if s is None:
        return None
    try:
        return float(s.replace(",", "").replace("$", ""))
    except ValueError:
        return None


def _header(text: str, key: str) -> str | None:
    m = re.search(rf"^\s*{re.escape(key)}:\s*(.+?)\s*$", text, re.MULTILINE)
    return m.group(1) if m else None


def _date8(s: str | None) -> str | None:
    if not s or not re.fullmatch(r"\d{8}", s):
        return None
    return f"{s[:4]}-{s[4:6]}-{s[6:]}"


def extract_xml(raw: bytes) -> bytes:
    m = re.search(rb"<XML>\s*(.*?)\s*</XML>", raw, re.DOTALL)
    if not m:
        raise ParseError("no <XML> block (no ownershipDocument)")
    return m.group(1)


def build_transaction(
    *,
    line_no: int,
    security_title: str | None,
    txn_date: str | None,
    code: str | None,
    acq_disp: str | None,
    shares: float | None,
    price: float | None,
    shares_after: float | None,
    direct_indirect: str | None,
    fn_ids: list[str],
    price_fn_ids: list[str],
    footnotes: dict[str, str],
    remarks: str | None,
    aff10b5_one: bool | None,
) -> Transaction:
    """One non-derivative line with its derived flags. Shared by the XML parser and the
    quarterly data set loader (history.py), so both sources get the same rules."""
    fn_ids = list(dict.fromkeys(fn_ids))
    price_fn_text = " ".join(footnotes.get(x, "") for x in price_fn_ids)
    price_from_fn = False
    if price is None and price_fn_text:
        m = _DOLLAR.search(price_fn_text)
        if m:
            price = _num(m.group(1))
            price_from_fn = price is not None

    if aff10b5_one:
        is_plan, method = True, "checkbox"
    elif any(mentions_10b5_1(footnotes.get(x)) for x in fn_ids) or mentions_10b5_1(remarks):
        is_plan, method = True, "footnote"
    else:
        is_plan, method = False, None
    note = None
    if code == "S":
        note = sale_note(" ".join([*(footnotes.get(x, "") for x in fn_ids), remarks or ""]))

    return Transaction(
        line_no=line_no,
        security_title=security_title,
        txn_date=txn_date,
        code=code,
        acq_disp=acq_disp,
        shares=shares,
        price=price,
        value_usd=round(shares * price, 2) if shares is not None and price is not None else None,
        shares_after=shares_after,
        direct_indirect=direct_indirect,
        is_10b5_1=is_plan,
        is_10b5_1_method=method,
        price_from_footnote=price_from_fn,
        price_is_weighted_avg=bool(_WEIGHTED.search(price_fn_text)),
        footnote_ids=fn_ids,
        sale_note=note,
    )


def parse_submission(raw: bytes) -> Filing:
    """Parse a full submission .txt (bytes) into a Filing. Raises ParseError."""
    head = raw[:20000].decode("latin-1")
    acc_dt = re.search(r"<ACCEPTANCE-DATETIME>(\d{14})", head)
    if not acc_dt:
        raise ParseError("no ACCEPTANCE-DATETIME in header")
    accession = _header(head, "ACCESSION NUMBER")
    if not accession:
        raise ParseError("no ACCESSION NUMBER in header")
    xml = extract_xml(raw)
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as e:
        raise ParseError(f"XML: {e}") from e
    if root.tag != "ownershipDocument":
        raise ParseError(f"unexpected root <{root.tag}>")

    form_type = _text(root, "documentType") or _header(head, "CONFORMED SUBMISSION TYPE")
    issuer_cik = _text(root, "issuer/issuerCik")
    if not issuer_cik:
        raise ParseError("no issuerCik")

    footnotes = {
        f.get("id"): " ".join("".join(f.itertext()).split())
        for f in root.findall("footnotes/footnote")
        if f.get("id")
    }
    remarks = _text(root, "remarks")
    aff_raw = _text(root, "aff10b5One")
    aff = None if aff_raw is None else aff_raw.lower() in ("1", "true")

    owners = []
    for o in root.findall("reportingOwner"):
        cik = _text(o, "reportingOwnerId/rptOwnerCik")
        if not cik:
            raise ParseError("reportingOwner without rptOwnerCik")
        rel = o.find("reportingOwnerRelationship")
        owners.append(
            Owner(
                cik=int(cik),
                name=_text(o, "reportingOwnerId/rptOwnerName") or "",
                is_director=_bool(rel, "isDirector") if rel is not None else False,
                is_officer=_bool(rel, "isOfficer") if rel is not None else False,
                officer_title=_text(rel, "officerTitle"),
                is_ten_pct=_bool(rel, "isTenPercentOwner") if rel is not None else False,
                is_other=_bool(rel, "isOther") if rel is not None else False,
                other_text=_text(rel, "otherText"),
            )
        )
    if not owners:
        raise ParseError("no reportingOwner")

    txns = []
    for i, t in enumerate(root.findall("nonDerivativeTable/nonDerivativeTransaction"), 1):
        txns.append(
            build_transaction(
                line_no=i,
                security_title=_text(t, "securityTitle/value"),
                txn_date=(_text(t, "transactionDate/value") or "")[:10] or None,
                code=_text(t, "transactionCoding/transactionCode"),
                acq_disp=_text(t, "transactionAmounts/transactionAcquiredDisposedCode/value"),
                shares=_num(_text(t, "transactionAmounts/transactionShares/value")),
                price=_num(_text(t, "transactionAmounts/transactionPricePerShare/value")),
                shares_after=_num(
                    _text(t, "postTransactionAmounts/sharesOwnedFollowingTransaction/value")
                ),
                direct_indirect=_text(t, "ownershipNature/directOrIndirectOwnership/value"),
                fn_ids=[f.get("id") for f in t.iter("footnoteId") if f.get("id")],
                price_fn_ids=[
                    f.get("id")
                    for f in t.findall("transactionAmounts/transactionPricePerShare/footnoteId")
                ],
                footnotes=footnotes,
                remarks=remarks,
                aff10b5_one=aff,
            )
        )

    return Filing(
        accession=accession,
        form_type=form_type or "",
        accepted_at=acceptance_to_utc(acc_dt.group(1)),
        filed_date=_date8(_header(head, "FILED AS OF DATE")),
        period_of_report=_text(root, "periodOfReport"),
        date_of_original_submission=_text(root, "dateOfOriginalSubmission"),
        issuer_cik=int(issuer_cik),
        issuer_name=_text(root, "issuer/issuerName"),
        ticker=_text(root, "issuer/issuerTradingSymbol"),
        foreign_ticker=_text(root, "issuer/issuerForeignTradingSymbol"),
        aff10b5_one=aff,
        owners=owners,
        transactions=txns,
        footnotes=footnotes,
        remarks=remarks,
        xml=xml,
    )
