"""Parsing of FortisBC Account Online pages. No Home Assistant imports here.

The portal is an HCL Axon JSF application with RichFaces/A4J postbacks. Component ids such as
``graph1:j_id232`` change between releases, so requests are always built from the page itself.
"""

from __future__ import annotations

import csv
from datetime import date
import io
import json
import re
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from .models import Account, BillEntry, Payment, Summary, UsagePeriod

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MON = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
DATE_RE = re.compile(_MON + r"\s+(\d{1,2}),?\s+(\d{4})", re.I)
PERIOD_RE = re.compile(
    _MON + r"\s+(\d{1,2})(?:,?\s+(\d{4}))?\s*[-\u2013]\s*" + _MON + r"\s+(\d{1,2}),?\s+(\d{4})", re.I
)
DMY_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
MONEY_RE = re.compile(r"(-)?\$\s*(-)?([\d,]+(?:\.\d+)?)\s*(CR)?", re.I)

#: Present on every page of a signed-in session (the "Log out" form).
LOGGED_IN_MARKER = "userinfi_logout_form"
CHALLENGE_RE = re.compile(
    r"<title>\s*just a moment|cf-chl-|challenges\.cloudflare\.com|class=\"g-recaptcha|h-captcha|hcaptcha\.com", re.I
)
CODE_FIELD_RE = re.compile(r"code|otp|passcode|verif|token", re.I)

A4J_RE = re.compile(
    r"(?P<name>[A-Za-z_]\w*)=function\((?P<args>[^)]*)\)\{A4J\.AJAX\.Submit\("
    r"'(?P<container>[^']*)','(?P<form>[^']*)',[^,]*,\{'actionUrl':'(?P<action>[^']+)'"
)
A4J_PARAMS_RE = re.compile(r"'parameters':\{([^{}]*)\}")
A4J_PARAM_RE = re.compile(r"'([^']+)':(?:([A-Za-z_]\w*)\|\|'([^']*)'|'([^']*)'|([A-Za-z_]\w*))")
A4J_DATA_RE = re.compile(r'<span id="_ajax:data"><!\[CDATA\[(.*?)\]\]></span>', re.S)
DOWNLOAD_RE = re.compile(
    r"opeDailyCnsmpReport\('[^']*',\s*this\.form\.id,\s*'([^']*)',\s*'([^']*)',\s*'([^']*)',\s*'([^']*)'\)"
)
ACCOUNT_LINK_RE = re.compile(r"'(account_summary:acctSummary\w*CmdLnkActNum\d+)'")


# ----------------------------------------------------------------------------- values


def _month(name: str) -> int:
    return _MONTHS.index(name[:3].lower()) + 1


def parse_date(text: str | None) -> date | None:
    """First 'Dec 2, 2026' style date in text."""
    match = DATE_RE.search(text or "")
    if not match:
        return None
    return date(int(match[3]), _month(match[1]), int(match[2]))


def parse_dmy(text: str | None) -> date | None:
    """A dd/mm/yyyy date (the usage data's format)."""
    match = DMY_RE.fullmatch((text or "").strip())
    if not match:
        return None
    return date(int(match[3]), int(match[2]), int(match[1]))


def parse_period(text: str | None) -> tuple[date, date] | None:
    """'Oct 10 - Nov 10, 2026' or 'Dec 12, 2026 - Jan 11, 2027' -> (start, end), inclusive."""
    match = PERIOD_RE.search(text or "")
    if not match:
        return None
    end = date(int(match[6]), _month(match[4]), int(match[5]))
    start_month = _month(match[1])
    year = int(match[3]) if match[3] else end.year - (1 if start_month > end.month else 0)
    return date(year, start_month, int(match[2])), end


def parse_money(text: str | None) -> float | None:
    """'$1,234.56' -> 1234.56; a leading minus or a trailing 'CR' makes it negative."""
    match = MONEY_RE.search(text or "")
    if not match:
        return None
    value = float(match[3].replace(",", ""))
    return -value if (match[1] or match[2] or match[4]) else value


def to_float(value: Any) -> float | None:
    """Number from the portal's strings ('13.70', '9'), or None."""
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def portal_date(day: date) -> str:
    """The portal's date format, e.g. 'Mar 14, 2026'."""
    return f"{_MONTHS[day.month - 1].capitalize()} {day.day}, {day.year}"


# ----------------------------------------------------------------------------- forms and pages


def soup(html: str) -> BeautifulSoup:
    """Parse a page."""
    return BeautifulSoup(html, "html.parser")


def form_fields(form: Tag) -> dict[str, str]:
    """What a browser posts for a form: inputs with their values, and the first submit button."""
    out: dict[str, str] = {}
    submit_seen = False
    for field in form.find_all("input"):
        name = field.get("name")
        kind = str(field.get("type") or "text").lower()
        if not name or kind in ("checkbox", "radio", "button", "image", "reset", "file"):
            continue
        if kind == "submit":
            if submit_seen:
                continue
            submit_seen = True
        out[str(name)] = str(field.get("value") or "")
    return out


def is_logged_in(html: str) -> bool:
    """A page of a signed-in session."""
    return LOGGED_IN_MARKER in html


def is_glitch(url: str) -> bool:
    """FortisBC's generic sign-in error page ('We are sorry, there has been a glitch')."""
    return "we-are-sorry" in url


def is_session_timeout(url: str) -> bool:
    """SiteMinder's 'session timed out' page (ciam.fortisbc.com/iam/im/timeout.jsp).

    FortisBC ends an idle session after 20-30 minutes; the next request lands here once, and only
    the attempt after that is offered the login form.
    """
    return "/timeout" in urlsplit(url).path.lower()


def is_challenge(html: str) -> bool:
    """A human check or bot challenge."""
    return bool(CHALLENGE_RE.search(html))


def login_form(page: BeautifulSoup) -> Tag | None:
    """The SiteMinder username/password form."""
    form = page.find("form", id="loginForm")
    if isinstance(form, Tag):
        return form
    for candidate in page.find_all("form"):
        if candidate.find("input", attrs={"type": "password"}):
            return candidate
    return None


def saml_form(page: BeautifulSoup) -> Tag | None:
    """The auto-posting form that carries a SAML response back to the portal."""
    field = page.find("input", attrs={"name": "SAMLResponse"})
    form = field.find_parent("form") if field else None
    return form if isinstance(form, Tag) and form.get("action") else None


def code_form(page: BeautifulSoup) -> tuple[Tag, str] | None:
    """A form asking for a verification code: (form, name of the code field)."""
    for form in page.find_all("form"):
        if form.find("input", attrs={"type": "password"}):
            continue
        for field in form.find_all("input"):
            kind = str(field.get("type") or "text").lower()
            label = f"{field.get('name') or ''} {field.get('id') or ''} {field.get('autocomplete') or ''}"
            if (
                kind in ("text", "number", "tel")
                and field.get("name")
                and (CODE_FIELD_RE.search(label) or "one-time-code" in label)
            ):
                return form, str(field["name"])
    return None


def page_error(page: BeautifulSoup) -> str | None:
    """Error text shown on a page, if any."""
    for node in page.select(".error, .alert-danger, [role=alert], .errorMessage"):
        text = " ".join(node.get_text(" ", strip=True).split())
        if text:
            return text[:200]
    return None


def navigation_request(html: str, page_url: str, key: str) -> tuple[str, dict[str, str]] | None:
    """POST that follows a menu link (``navigation:<key>``) from the current page."""
    form = soup(html).find("form", id="navigation")
    if not isinstance(form, Tag):
        return None
    data = form_fields(form)
    data[f"navigation:{key}"] = f"navigation:{key}"
    return urljoin(page_url, str(form.get("action") or page_url)), data


def a4j_request(html: str, page_url: str, prefix: str, positional: tuple[str, ...] = ()) -> tuple[str, dict[str, str]]:
    """POST for an A4J function defined on the page, as if called with ``positional`` arguments.

    The page defines e.g. ``loadConsumpGraph=function(a,b,...){A4J.AJAX.Submit('_viewRoot','graph1',null,
    {'actionUrl':...,'parameters':{'a':a||'',...,'graph1:j_id232':'graph1:j_id232'}})}``; arguments
    left out take the defaults written into the page (account, contract and installation numbers).
    """
    for match in A4J_RE.finditer(html):
        if not match["name"].startswith(prefix):
            continue
        params_match = A4J_PARAMS_RE.search(html, match.end())
        if not params_match:
            break
        names = [arg.strip() for arg in match["args"].split(",") if arg.strip()]
        given = dict(zip(names, positional, strict=False))
        params: dict[str, str] = {}
        for key, ident, default, literal, bare in A4J_PARAM_RE.findall(params_match[1]):
            if ident:
                params[key] = given.get(ident) or default
            elif bare:
                params[key] = given.get(bare, "")
            else:
                params[key] = literal
        form = soup(html).find("form", id=match["form"])
        state = form.find("input", attrs={"name": "javax.faces.ViewState"}) if isinstance(form, Tag) else None
        if not isinstance(state, Tag):
            raise ValueError(f"no view state for form {match['form']}")
        data = {
            "AJAXREQUEST": match["container"],
            match["form"]: match["form"],
            "javax.faces.ViewState": str(state.get("value") or ""),
            **params,
        }
        return urljoin(page_url, match["action"]), data
    raise ValueError(f"no {prefix} function on the page")


def js_literal(text: str) -> Any:
    """Parse a JavaScript object literal that uses single-quoted strings (A4J's data format)."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        char = text[i]
        if char in "'\"":
            j, buf = i + 1, []
            while j < n and text[j] != char:
                if text[j] == "\\" and j + 1 < n:
                    nxt = text[j + 1]
                    buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
                    j += 2
                    continue
                buf.append(text[j])
                j += 1
            out.append(json.dumps("".join(buf)))
            i = j + 1
        else:
            out.append(char)
            i += 1
    return json.loads("".join(out))


def parse_a4j_data(xml: str) -> dict[str, Any]:
    """The data object of an A4J response (``<span id="_ajax:data">``)."""
    match = A4J_DATA_RE.search(xml)
    if not match:
        raise ValueError("no data in the A4J response")
    data = js_literal(match[1].strip())
    if not isinstance(data, dict):
        raise ValueError("unexpected A4J data")
    return data


# ----------------------------------------------------------------------------- portal pages


def parse_summary(html: str) -> Summary:
    """The account summary box (balance, last bill, next bill, last payment, account number)."""
    page = soup(html)
    box = page.find("form", id="summarySectionForm")
    section = box if isinstance(box, Tag) else page
    summary = Summary()
    account = re.search(r"Account number:\s*(\d+)", section.get_text(" ", strip=True))
    if account:
        summary.account = account[1]
    owe = section.select_one(".text-ahead")
    if owe is not None:
        summary.balance = parse_money(owe.get_text("", strip=True))
        flag = section.select_one(".text-success1")
        if summary.balance and flag is not None and re.search(r"\bCR\b|credit", flag.get_text(" "), re.I):
            summary.balance = -abs(summary.balance)
    last_bill = section.select_one(".last-bill")
    if last_bill is not None:
        currency = last_bill.select_one(".currency")
        summary.last_bill_amount = parse_money(currency.get_text("", strip=True) if currency else None)
        text = last_bill.get_text(" ", strip=True)
        summary.last_bill_due = parse_date(text)
        summary.pre_authorized = "withdraw" in text.lower()
    next_bill = section.select_one(".next-bill")
    if next_bill is not None:
        summary.next_bill_date = parse_date(next_bill.get_text(" ", strip=True))
    payment = section.select_one(".last-payment")
    if payment is not None:
        currency = payment.select_one(".currency")
        summary.last_payment_amount = parse_money(currency.get_text("", strip=True) if currency else None)
        summary.last_payment_date = parse_date(payment.get_text(" ", strip=True))
    return summary


def parse_usage_periods(data: dict[str, Any]) -> list[UsagePeriod]:
    """Billing periods (dates, days, GJ, average temperature) from the usage A4J data."""
    periods: dict[date, UsagePeriod] = {}
    for key in ("consDetListPrevGraph", "consDetListCurrGraph"):
        for row in data.get(key) or []:
            if not isinstance(row, dict):
                continue
            start, end = parse_dmy(row.get("fromDateRet")), parse_dmy(row.get("toDateRet"))
            gj = to_float(row.get("billConsumptionRetNumber"))
            if start is None or end is None or gj is None or end < start:
                continue
            days = to_float(row.get("billDaysRet"))
            periods[start] = UsagePeriod(
                start=start,
                end=end,
                days=int(days) if days else (end - start).days + 1,
                gj=gj,
                avg_temp=to_float(row.get("avgTempRet")),
            )
    return [periods[key] for key in sorted(periods)]


def parse_bill_history(html: str) -> tuple[list[BillEntry], list[Payment]]:
    """Bills (period, amount, PDF link) and payments from the bill & payment history page."""
    bills: list[BillEntry] = []
    payments: list[Payment] = []
    for row in soup(html).find_all("tr"):
        cells = [" ".join(cell.get_text(" ", strip=True).split()) for cell in row.find_all("td")]
        if len(cells) < 3:
            continue
        kind = cells[1].lower()
        if kind == "bill":
            period = parse_period(cells[0])
            if period is None:
                continue
            link = row.find("a", href=re.compile("viewPDF"))
            bills.append(
                BillEntry(
                    start=period[0],
                    end=period[1],
                    amount=parse_money(cells[2]),
                    pdf_url=str(link["href"]) if isinstance(link, Tag) else None,
                )
            )
        elif kind == "payment":
            day, amount = parse_date(cells[0]), parse_money(cells[2])
            if day is not None and amount is not None:
                payments.append(Payment(day, abs(amount)))
    bills.sort(key=lambda bill: bill.start)
    payments.sort(key=lambda payment: payment.date)
    return bills, payments


def bill_history_filter_request(html: str, page_url: str, months: int) -> tuple[str, dict[str, str]] | None:
    """POST that shows the last ``months`` months of bills (the page opens on 6)."""
    form = soup(html).find("form", id="billPymtHistory")
    if not isinstance(form, Tag):
        return None
    select = form.find("select", attrs={"name": re.compile("selectRecentPymtFilter")})
    if not isinstance(select, Tag):
        return None
    values = [str(option.get("value")) for option in select.find_all("option")]
    wanted = f"-{months}"
    if wanted not in values:
        ranges = [int(value) for value in values if re.fullmatch(r"-\d+", value)]
        if not ranges:
            return None
        wanted = str(min(ranges))
    data = form_fields(form)
    data[str(select["name"])] = wanted
    return urljoin(page_url, str(form.get("action") or page_url)), data


def parse_accounts(html: str) -> list[Account]:
    """Natural gas accounts listed on the accounts summary page."""
    form = soup(html).find("form", id="account_summary")
    if not isinstance(form, Tag):
        return []
    accounts: dict[str, Account] = {}
    for link in form.find_all("a", onclick=True):
        key = ACCOUNT_LINK_RE.search(str(link["onclick"]))
        number = link.get_text(strip=True)
        if key and number.isdigit():
            accounts.setdefault(number, Account(number=number, link=key[1]))
    return list(accounts.values())


def account_request(html: str, page_url: str, account: Account) -> tuple[str, dict[str, str]] | None:
    """POST that opens an account from the accounts summary page."""
    form = soup(html).find("form", id="account_summary")
    if not isinstance(form, Tag) or not account.link:
        return None
    data = form_fields(form)
    data[account.link] = account.link
    return urljoin(page_url, str(form.get("action") or page_url)), data


def download_params(html: str) -> dict[str, str] | None:
    """Arguments of the usage page's 'Download file' button (contract, move-in/out, installation)."""
    match = DOWNLOAD_RE.search(html)
    if not match:
        return None
    return {"contractNumber": match[1], "moveinDate": match[2], "moveOutDate": match[3], "instlNumber": match[4]}


def move_in_date(html: str) -> date | None:
    """When the account started, from the usage history page."""
    params = download_params(html)
    return parse_date(params["moveinDate"]) if params else None


def parse_interval_csv(text: str) -> list[dict[str, str]]:
    """Rows of the usage download (``Serial No,Register,Date,FromTime,ToTime,Value,Unit,...``).

    Empty for meters read by hand; the advanced (AMI) meters are expected to fill it.
    """
    reader = csv.DictReader(io.StringIO(text.strip()))
    rows = []
    for row in reader:
        clean = {str(key).strip(): (value or "").strip() for key, value in row.items() if key}
        if any(clean.values()):
            rows.append(clean)
    return rows
