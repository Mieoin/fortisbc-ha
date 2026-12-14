"""Client for FortisBC Account Online (accounts.fortisbc.com). No Home Assistant imports here.

Sign-in is SAML 2.0 through CA SiteMinder:

1. ``GET accounts.fortisbc.com/.../login.xhtml`` redirects with a signed SAML request to
   ``ciamidp.fortisbc.com`` and on to the login form at ``ciam.fortisbc.com/.../fbclogin.fcc``.
2. The form is posted with the username and password; SiteMinder sets ``SMSESSION`` and its IdP
   answers with an auto-posting form that carries a ``SAMLResponse``.
3. That form is posted to the portal's ``sso/AOConsumerService``, which opens the account summary.

While the SiteMinder session lasts, step 2 is skipped (the IdP answers straight away), so cookies
are kept in the client's own cookie jar and the password is only posted when FortisBC asks for it.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
import logging
from urllib.parse import quote, urlencode, urljoin, urlsplit

import aiohttp
from bs4 import Tag
from yarl import URL

from . import parsers
from .models import Account, BillEntry, Payment, Summary, UsagePeriod

_LOGGER = logging.getLogger(__name__)

PORTAL = "https://accounts.fortisbc.com"
APP = PORTAL + "/hcl-axon.com~iem~cssweb"
LOGIN_URL = APP + "/login.xhtml"
SUMMARY_URL = APP + "/pages/account/account_details.xhtml"
DOWNLOAD_URL = APP + "/cnsmpServlet"

MAX_REDIRECTS = 15
#: Sign-in steps (SAML posts, the password, a code) before giving up.
MAX_SIGN_IN_STEPS = 5
TIMEOUT = aiohttp.ClientTimeout(total=60)


class FortisBCError(Exception):
    """Base class for FortisBC errors."""


class FortisBCConnectionError(FortisBCError):
    """FortisBC could not be reached, or answered with a server error. Try again later."""


class FortisBCPortalError(FortisBCError):
    """The portal answered with a page this client does not understand."""


class FortisBCAuthError(FortisBCError):
    """FortisBC did not accept the username or password."""


class FortisBCCodeRequired(FortisBCError):
    """FortisBC asks for a verification code (sent by email)."""

    def __init__(self, message: str = "verification code required", *, rejected: bool = False) -> None:
        """Rejected: a code was entered and FortisBC asked again."""
        super().__init__(message)
        self.rejected = rejected


@dataclass(slots=True)
class Page:
    """A fetched page."""

    url: str
    status: int
    text: str


@dataclass(slots=True)
class _CodeForm:
    action: str
    fields: dict[str, str]
    field: str


def _path(url: str) -> str:
    """Host and path for debug logs (queries can carry tokens)."""
    parts = urlsplit(url)
    return f"{parts.netloc}{parts.path}"


class FortisBCClient:
    """Signs in to Account Online and reads one natural gas account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        account: str | None = None,
    ) -> None:
        """Session: a client session with its own cookie jar (the sign-in sets many cookies)."""
        self._session = session
        self._username = username
        self._password = password
        self._account = account
        self._lock = asyncio.Lock()
        #: The last full portal page; menu links are followed from it.
        self._page: Page | None = None
        self._usage_page: Page | None = None
        self._code_form: _CodeForm | None = None

    async def async_close(self) -> None:
        """Release the client's session (it owns it: see coordinator.create_client).

        ``detach()``, not ``close()``: Home Assistant's sessions share one connector, and HA replaces
        their ``close()`` with a warning. Detaching ends the session and leaves the connector open.
        """
        self._session.detach()

    @property
    def account(self) -> str | None:
        """The account this client reads (None: whichever the portal opens)."""
        return self._account

    @account.setter
    def account(self, value: str | None) -> None:
        self._account = value

    # ------------------------------------------------------------------ HTTP

    async def _fetch(
        self,
        method: str,
        url: str,
        data: dict[str, str] | None = None,
        *,
        follow: bool = True,
        headers: dict[str, str] | None = None,
    ) -> Page:
        """Request with redirects followed by hand.

        URLs are sent byte for byte (``encoded=True``): yarl would otherwise normalise the query,
        which breaks the signature on SAML redirect URLs. Plain-http redirects to FortisBC hosts are
        upgraded so the portal's session cookie is never sent unencrypted.
        """
        for _ in range(MAX_REDIRECTS):
            try:
                async with self._session.request(
                    method,
                    URL(url, encoded=True),
                    data=data,
                    headers=headers,
                    allow_redirects=False,
                    timeout=TIMEOUT,
                ) as resp:
                    text = await resp.text(errors="replace")
                    status, location = resp.status, resp.headers.get("Location")
            except (aiohttp.ClientError, TimeoutError) as err:
                raise FortisBCConnectionError(f"FortisBC could not be reached ({type(err).__name__})") from err
            _LOGGER.debug("%s %s -> %s", method, _path(url), status)
            if follow and status in (301, 302, 303, 307, 308) and location:
                url = urljoin(url, location)
                host = urlsplit(url).hostname or ""
                if url.startswith("http://") and (host == "fortisbc.com" or host.endswith(".fortisbc.com")):
                    url = "https://" + url[len("http://") :]
                if status in (301, 302, 303):
                    method, data = "GET", None
                continue
            if status >= 500:
                raise FortisBCConnectionError(f"FortisBC answered HTTP {status}")
            if status >= 400:
                raise FortisBCPortalError(f"FortisBC answered HTTP {status} for {_path(url)}")
            return Page(url, status, text)
        raise FortisBCPortalError("too many redirects")

    async def _fetch_bytes(self, url: str) -> bytes:
        try:
            async with self._session.get(URL(url, encoded=True), timeout=TIMEOUT) as resp:
                body = await resp.read()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise FortisBCConnectionError(f"FortisBC could not be reached ({type(err).__name__})") from err
        _LOGGER.debug("GET %s -> %s (%d bytes)", _path(url), status, len(body))
        if status >= 500:
            raise FortisBCConnectionError(f"FortisBC answered HTTP {status}")
        if status >= 400:
            raise FortisBCPortalError(f"FortisBC answered HTTP {status} for {_path(url)}")
        return body

    # ------------------------------------------------------------------ sign-in

    async def async_login(self) -> None:
        """Sign in afresh (the config flow's check). Raises FortisBCCodeRequired if a code is needed."""
        async with self._lock:
            self._code_form = None
            await self._sign_in(await self._fetch("GET", LOGIN_URL))

    async def async_submit_code(self, code: str) -> None:
        """Finish a sign-in that stopped at FortisBCCodeRequired."""
        async with self._lock:
            form = self._code_form
            if form is None:
                raise FortisBCPortalError("no verification code was asked for")
            page = await self._fetch("POST", form.action, {**form.fields, form.field: code.strip()})
            await self._sign_in(page, password_sent=True, code_sent=True)

    async def _sign_in(self, page: Page, *, password_sent: bool = False, code_sent: bool = False) -> None:
        """Walk the sign-in pages until the portal shows a signed-in page."""
        for _ in range(MAX_SIGN_IN_STEPS):
            if parsers.is_glitch(page.url):
                raise FortisBCPortalError("FortisBC's sign-in service reported an error")
            if parsers.is_logged_in(page.text):
                self._page, self._code_form = page, None
                return
            doc = parsers.soup(page.text)
            if (saml := parsers.saml_form(doc)) is not None:
                page = await self._fetch("POST", urljoin(page.url, str(saml["action"])), parsers.form_fields(saml))
                continue
            if (login := parsers.login_form(doc)) is not None:
                if password_sent:
                    _LOGGER.debug("FortisBC showed the login form again: %s", parsers.page_error(doc))
                    raise FortisBCAuthError("FortisBC did not accept the username or password")
                page = await self._post_credentials(page, login)
                password_sent = True
                continue
            if (found := parsers.code_form(doc)) is not None:
                form, field = found
                self._code_form = _CodeForm(
                    urljoin(page.url, str(form.get("action") or page.url)), parsers.form_fields(form), field
                )
                raise FortisBCCodeRequired(rejected=code_sent)
            if parsers.is_challenge(page.text):
                raise FortisBCPortalError("FortisBC is showing a human check; sign in once in a browser")
            raise FortisBCPortalError(f"unexpected page during sign-in ({_path(page.url)})")
        raise FortisBCPortalError("sign-in did not finish")

    async def _post_credentials(self, page: Page, form: Tag) -> Page:
        data = parsers.form_fields(form)
        user = form.find("input", attrs={"name": "user"}) or form.find("input", attrs={"type": ["text", "email"]})
        password = form.find("input", attrs={"type": "password"})
        if user is None or password is None:
            raise FortisBCPortalError("the login form changed")
        data[str(user["name"])] = self._username
        data[str(password["name"])] = self._password
        if "password_text" in data:  # the "show password" twin; the page's script copies the password
            data["password_text"] = self._password
        # The form asks SiteMinder to keep the credentials in a 30-day cookie (SMDATA); not needed.
        data.pop("smsavecreds", None)
        action = urljoin(page.url, str(form["action"])) if form.get("action") else page.url
        _LOGGER.debug("Posting credentials to %s", _path(action))
        return await self._fetch("POST", action, data)

    async def _ensure_session(self) -> Page:
        """Open the account summary, signing in only if FortisBC asks for the password."""
        page = await self._fetch("GET", SUMMARY_URL)
        if not parsers.is_logged_in(page.text):
            if parsers.is_session_timeout(page.url):
                _LOGGER.debug("FortisBC ended the idle session; signing in again")
                self._session.cookie_jar.clear()
                page = await self._fetch("GET", LOGIN_URL)
            await self._sign_in(page)
            assert self._page is not None
            page = self._page
            if "summarySectionForm" not in page.text:
                page = await self._fetch("GET", SUMMARY_URL)
                if not parsers.is_logged_in(page.text):
                    raise FortisBCPortalError("signed in, but the account summary did not open")
        self._page = page
        await self._select_account()
        return self._page

    async def _navigate(self, key: str) -> Page:
        """Follow a menu link (``navigation:<key>``) from the current page."""
        for attempt in range(2):
            current = self._page if self._page is not None and attempt == 0 else await self._ensure_session()
            request = parsers.navigation_request(current.text, current.url, key)
            if request is None:
                self._page = None
                continue
            page = await self._fetch("POST", *request)
            if parsers.is_logged_in(page.text):
                self._page = page
                return page
            self._page = None  # the session ended between two requests: sign in again
        raise FortisBCPortalError(f"could not open the {key} page")

    async def _select_account(self) -> None:
        """Switch the portal to the configured account, if the login holds several."""
        assert self._page is not None
        wanted = (self._account or "").lstrip("0")
        if not wanted or (parsers.parse_summary(self._page.text).account or "").lstrip("0") == wanted:
            return
        page = await self._navigate("multipleAccount")
        account = next((a for a in parsers.parse_accounts(page.text) if a.number.lstrip("0") == wanted), None)
        request = parsers.account_request(page.text, page.url, account) if account else None
        if request is None:
            raise FortisBCPortalError("the configured account is not listed for this login")
        page = await self._fetch("POST", *request)
        if (parsers.parse_summary(page.text).account or "").lstrip("0") != wanted:
            raise FortisBCPortalError("could not open the configured account")
        self._page = page

    # ------------------------------------------------------------------ data

    async def async_get_summary(self) -> Summary:
        """Balance, last bill, next bill date and last payment."""
        async with self._lock:
            page = await self._ensure_session()
            summary = parsers.parse_summary(page.text)
            if summary.account is None:
                raise FortisBCPortalError("the account summary page changed")
            return summary

    async def async_get_accounts(self) -> list[Account]:
        """Natural gas accounts on this login (the first is the one the portal opens)."""
        async with self._lock:
            page = await self._ensure_session()
            current = parsers.parse_summary(page.text).account
            listed = parsers.parse_accounts((await self._navigate("multipleAccount")).text)
            if not listed and current:
                listed = [Account(current)]
            return listed

    async def async_get_usage(self, since: date, until: date) -> list[UsagePeriod]:
        """Billing periods with GJ and average temperature, from the usage history page."""
        async with self._lock:
            page = await self._navigate("consumptionHistory")
            self._usage_page = page
            start = max(since, parsers.move_in_date(page.text) or since)
            try:
                url, data = parsers.a4j_request(
                    page.text,
                    page.url,
                    "loadConsumpGraph",
                    (parsers.portal_date(start), parsers.portal_date(until), "ABC"),
                )
                answer = await self._fetch("POST", url, data, follow=False, headers={"Accept": "*/*"})
                return parsers.parse_usage_periods(parsers.parse_a4j_data(answer.text))
            except ValueError as err:
                raise FortisBCPortalError(f"usage history: {err}") from err

    async def async_get_interval_rows(self, since: date, until: date) -> list[dict[str, str]]:
        """Rows of the usage download (empty until the meter reports by itself)."""
        async with self._lock:
            page = self._usage_page or await self._navigate("consumptionHistory")
            params = parsers.download_params(page.text)
            if params is None:
                raise FortisBCPortalError("usage download not offered")
            query = {
                "cnsmpHistoryType": "daily",
                "formatType": "1",  # CSV
                **params,
                "frmdate": parsers.portal_date(since),
                "todate": parsers.portal_date(until),
            }
            body = await self._fetch_bytes(f"{DOWNLOAD_URL}?{urlencode(query, quote_via=quote)}")
            return parsers.parse_interval_csv(body.decode("utf-8", "replace"))

    async def async_get_bill_history(self, months: int) -> tuple[list[BillEntry], list[Payment]]:
        """Bills (with PDF links) and payments from the last ``months`` months."""
        async with self._lock:
            page = await self._navigate("paymentHistory")
            request = parsers.bill_history_filter_request(page.text, page.url, months)
            if request is not None:
                filtered = await self._fetch("POST", *request)
                if parsers.is_logged_in(filtered.text):
                    page = self._page = filtered
            return parsers.parse_bill_history(page.text)

    async def async_get_bill_pdf(self, bill: BillEntry) -> bytes:
        """A bill's PDF (fetch the bill history first: the links belong to the session)."""
        if not bill.pdf_url:
            raise FortisBCPortalError("no PDF for this bill")
        async with self._lock:
            body = await self._fetch_bytes(urljoin(PORTAL, bill.pdf_url))
        if not body.startswith(b"%PDF-"):
            raise FortisBCPortalError("the bill link did not return a PDF")
        return body
