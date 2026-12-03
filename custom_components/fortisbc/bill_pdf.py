"""Read the figures on a FortisBC natural gas bill PDF. No Home Assistant imports here.

Only amounts, dates, rates and meter readings are kept; names, addresses, account, meter and
point-of-delivery numbers are never extracted.
"""

from __future__ import annotations

import io
import logging
import re

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from .models import BillDetails, LineItem, MeterReading
from .parsers import DATE_RE, parse_date, parse_period

_NUM = r"([\d,]+(?:\.\d+)?)"
_FILL = r"[\s_]*"
_AMOUNT = r"\$\s*([\d,]+\.\d\d)"
_DATE = DATE_RE.pattern

LINE_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("basic", re.compile(r"Basic charge \((\d+) days? at " + _NUM + r" per day\)" + _FILL + _AMOUNT, re.I)),
    ("delivery", re.compile(r"Delivery \(" + _NUM + r" GJ at " + _NUM + r" per GJ\)" + _FILL + _AMOUNT, re.I)),
    (
        "storage_transport",
        re.compile(
            r"Storage (?:&|and) transport \(" + _NUM + r" GJ at " + _NUM + r" per GJ\)\s*"
            r"(?:\{\s*Including " + _NUM + r" GJ RNG\s*\})?" + _FILL + _AMOUNT,
            re.I,
        ),
    ),
    ("cost_of_gas", re.compile(r"Cost of gas \(" + _NUM + r" GJ at " + _NUM + r" per GJ\)" + _FILL + _AMOUNT, re.I)),
)
PERIOD_RE = re.compile(r"Gas charges:\s*([A-Za-z]{3}[^$_]*?\d{4})", re.I)
BILLING_PERIOD_RE = re.compile(r"Billing period:\s*([A-Za-z]{3}[^$_]*?\d{4})", re.I)
TOTAL_RE = re.compile(r"Total gas charges" + _FILL + _AMOUNT, re.I)
LEVY_RE = re.compile(r"clean energy levy \(" + _NUM + r"% of[^)]*\)" + _FILL + _AMOUNT, re.I)
GST_RE = re.compile(r"GST \(" + _NUM + r"% of[^)]*\)" + _FILL + _AMOUNT, re.I)
BILL_DATE_RE = re.compile(r"Billing date:\s*(" + _DATE + ")", re.I)
DUE_RE = re.compile(r"Due date:\s*(" + _DATE + r")|Due (?:[A-Za-z]+day,\s*)?(" + _DATE + ")", re.I)
READING_RE = re.compile(r"(This|Last) bill (actual|estimated) reading:\s*(\d+)\s*\((" + _DATE + r")\)", re.I)
FACTOR_RE = re.compile(r"Conversion factor:\s*(\d+\.\d+)", re.I)

#: Line items + levy + GST may differ from the printed total by rounding only.
TOLERANCE = 0.03


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def pdf_text(data: bytes) -> str:
    """Text of every page. Raises ValueError for something that isn't a readable PDF."""
    pypdf_log = logging.getLogger("pypdf")
    level = pypdf_log.level
    pypdf_log.setLevel(logging.ERROR)  # font-encoding warnings on every FortisBC bill
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except (PyPdfError, OSError, ValueError) as err:
        raise ValueError(f"unreadable PDF ({type(err).__name__})") from err
    finally:
        pypdf_log.setLevel(level)


def parse_bill_text(text: str) -> BillDetails:
    """Figures from a bill's text. Raises ValueError if the period or total can't be found."""
    flat = " ".join(text.split())
    match = PERIOD_RE.search(flat) or BILLING_PERIOD_RE.search(flat)
    period = parse_period(match[1]) if match else None
    total = TOTAL_RE.search(flat)
    if period is None or total is None:
        raise ValueError("not a FortisBC gas bill, or its layout changed")

    bill = BillDetails(start=period[0], end=period[1], total=_num(total[1]))
    for kind, pattern in LINE_RES:
        for line in pattern.finditer(flat):
            groups = line.groups()
            if kind == "storage_transport" and groups[2]:
                bill.rng_gj = round((bill.rng_gj or 0.0) + _num(groups[2]), 3)
            bill.items.append(LineItem(kind, _num(groups[0]), _num(groups[1]), _num(groups[-1])))
    delivered = [item.quantity for item in bill.items if item.kind == "delivery"]
    stored = [item.quantity for item in bill.items if item.kind == "storage_transport"]
    if delivered or stored:
        bill.gj = round(sum(delivered or stored), 3)

    if levy := LEVY_RE.search(flat):
        bill.levy_pct, bill.levy_amount = _num(levy[1]), _num(levy[2])
    if gst := GST_RE.search(flat):
        bill.gst_pct, bill.gst_amount = _num(gst[1]), _num(gst[2])
    if bill.levy_amount is not None:
        # The levy line ends in "CR" on the PDF, but on every bill seen it is a charge:
        # trust whichever sign makes the lines add up to the total.
        items = sum(item.amount for item in bill.items) + (bill.gst_amount or 0.0)
        if abs(items - bill.levy_amount - bill.total) <= TOLERANCE < abs(items + bill.levy_amount - bill.total):
            bill.levy_amount = -bill.levy_amount

    if bill_date := BILL_DATE_RE.search(flat):
        bill.bill_date = parse_date(bill_date[1])
    if due := DUE_RE.search(flat):
        bill.due_date = parse_date(due[1] or due[5])
    for reading in READING_RE.finditer(flat):
        value = MeterReading(int(reading[3]), parse_date(reading[4]) or bill.end, reading[2].lower() == "estimated")
        if reading[1].lower() == "this":
            bill.reading = value
        else:
            bill.previous_reading = value
    if factor := FACTOR_RE.search(flat):
        bill.conversion_factor = float(factor[1])
    return bill


def parse_bill_pdf(data: bytes) -> BillDetails:
    """Figures from a bill PDF (blocking: run it in an executor)."""
    return parse_bill_text(pdf_text(data))
