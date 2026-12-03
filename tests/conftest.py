"""Shared fixtures for the FortisBC tests.

Fixture pages in tests/fixtures/ copy the structure of FortisBC's pages with made-up figures:
no names, addresses, or account, meter or point-of-delivery numbers.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

pytest_plugins = "pytest_homeassistant_custom_component"

FIXTURES = Path(__file__).parent / "fixtures"
PORTAL = "https://accounts.fortisbc.com/hcl-axon.com~iem~cssweb"
SUMMARY_URL = f"{PORTAL}/pages/account/account_details.xhtml"
LOGIN_URL = f"{PORTAL}/login.xhtml"
#: A signed SAML redirect: its escapes must reach the server unchanged.
IDP_URL = (
    "https://ciamidp.fortisbc.com:443/affwebservices/public/saml2sso?"
    "SigAlg=http%3A%2F%2Fwww.w3.org%2F2001%2F04%2Fxmldsig-more%23rsa-sha256&SAMLRequest=ab%2Bc%2Fd%3D"
)
FORM_URL = "https://ciam.fortisbc.com/siteminderagent/forms/fbclogin.fcc?TYPE=33554432&TARGET=-SM-x"
ASSERTION_URL = "https://ciamidp.fortisbc.com/affwebservices/public/saml2sso?SMASSERTIONREF=QUERY"


def load_fixture(name: str) -> str:
    """A fixture file's text."""
    return (FIXTURES / name).read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock: Any, enable_custom_integrations: Any) -> None:
    """Load custom_components/ in every test, with a recorder (the integration depends on it).

    recorder_mock comes first: it must be set up before hass.
    """


class FakeResponse:
    """Just enough of aiohttp's response."""

    def __init__(
        self, status: int = 200, text: str = "", headers: dict[str, str] | None = None, body: bytes | None = None
    ):
        self.status = status
        self._text = text
        self.headers = headers or {}
        self._body = body

    async def text(self, errors: str = "strict") -> str:
        return self._text

    async def read(self) -> bytes:
        return self._body if self._body is not None else self._text.encode()

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeCookieJar:
    """Counts clear() calls."""

    def __init__(self) -> None:
        self.cleared = 0

    def clear(self) -> None:
        self.cleared += 1


Responder = FakeResponse | BaseException | Callable[[str, dict[str, str] | None], FakeResponse]


class FakeSession:
    """Answers requests from routes (method + URL prefix); the newest matching route wins.

    Each route serves its responses in order and keeps repeating the last one.
    """

    def __init__(self) -> None:
        self.routes: list[tuple[str, str, deque[Responder]]] = []
        self.calls: list[tuple[str, Any, dict[str, str] | None]] = []
        self.closed = False
        self.cookie_jar = FakeCookieJar()

    def add(self, method: str, prefix: str, *responses: Responder) -> FakeSession:
        self.routes.insert(0, (method, prefix, deque(responses)))
        return self

    def request(self, method: str, url: Any, data: dict[str, str] | None = None, **_: Any) -> FakeResponse:
        self.calls.append((method, url, data))
        text = str(url)
        for route_method, prefix, queue in self.routes:
            if route_method == method and text.startswith(prefix):
                answer = queue[0] if len(queue) == 1 else queue.popleft()
                if isinstance(answer, BaseException):
                    raise answer
                if callable(answer):
                    return answer(text, data)
                return answer
        raise AssertionError(f"unexpected request {method} {text}")

    def get(self, url: Any, **kwargs: Any) -> FakeResponse:
        return self.request("GET", url, **kwargs)

    async def close(self) -> None:
        self.closed = True

    def posted(self, prefix: str) -> list[dict[str, str] | None]:
        """Form data of the POSTs to URLs starting with prefix."""
        return [data for method, url, data in self.calls if method == "POST" and str(url).startswith(prefix)]


def page(name: str, status: int = 200) -> FakeResponse:
    """A fixture page."""
    return FakeResponse(status, load_fixture(name))


def redirect(location: str, status: int = 302) -> FakeResponse:
    """A redirect."""
    return FakeResponse(status, "", {"Location": location})


def sign_in_routes(session: FakeSession, *, summary: str = "summary.html") -> FakeSession:
    """The whole SAML sign-in, ending on the account summary (http redirect included)."""
    session.add("GET", SUMMARY_URL, page(summary))
    session.add("GET", LOGIN_URL, redirect(IDP_URL))
    session.add("GET", "https://ciamidp.fortisbc.com/affwebservices", redirect(FORM_URL))
    session.add("GET", FORM_URL, page("login_page.html"))
    session.add("POST", FORM_URL, redirect(ASSERTION_URL))
    session.add("GET", ASSERTION_URL, page("saml_post.html"))
    session.add(
        "POST",
        f"{PORTAL}/sso/AOConsumerService",
        redirect("http://accounts.fortisbc.com/hcl-axon.com~iem~cssweb/pages/account/account_details.xhtml"),
    )
    return session


@pytest.fixture
def session() -> FakeSession:
    """An empty fake session."""
    return FakeSession()


def make_pdf(lines: list[str]) -> bytes:
    """A one-page PDF with the lines as text (Helvetica, latin-1)."""

    def escape(line: str) -> str:
        return line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    content = "BT /F1 8 Tf 10 TL 30 980 Td\n" + "\n".join(f"({escape(line)}) Tj T*" for line in lines) + "\nET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 1000] /Resources << /Font << /F1 5 0 R >> >> "
        "/Contents 4 0 R >>",
        f"<< /Length {len(content.encode('latin-1'))} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


@pytest.fixture
def bill_pdf() -> bytes:
    """The synthetic bill as a PDF."""
    return make_pdf(load_fixture("bill.txt").splitlines())


def other_account_summary() -> str:
    """The summary page of a second account on the same login."""
    return load_fixture("summary.html").replace("Account number: 1234567", "Account number: 7654321")


def portal_post(url: str, data: dict[str, str] | None) -> FakeResponse:
    """The portal's answers to menu links, A4J calls, the bill filter and account links."""
    data = data or {}
    if "AJAXREQUEST" in data:
        return page("usage_a4j.xml")
    pages = {
        "navigation:paymentHistory": "bill_history.html",
        "navigation:consumptionHistory": "usage_history.html",
        "navigation:multipleAccount": "accounts.html",
        "billPymtHistory:selectRecentPymtFilter": "bill_history.html",
        "account_summary:acctSummaryGASCmdLnkActNum1": "summary.html",
    }
    for key, name in pages.items():
        if key in data:
            return page(name)
    if "account_summary:acctSummaryGASCmdLnkActNum2" in data:
        return FakeResponse(200, other_account_summary())
    raise AssertionError(f"unexpected portal POST {url} {sorted(data)}")


def portal_routes(session: FakeSession) -> FakeSession:
    """A signed-in portal: the summary opens directly, menu links and postbacks work."""
    session.add("GET", SUMMARY_URL, page("summary.html"))
    session.add("POST", f"{PORTAL}/pages/", portal_post)
    return session


DOWNLOAD = f"{PORTAL}/cnsmpServlet"
CSV_HEADER = "Serial No,Register,Date,FromTime,ToTime,Value,Unit,Calorific Value,Profile,\n"
PDF_NOV = f"{PORTAL}/viewPDF?recInvSeqUID=00000000-fake-0000-0000-000000000003"
PDF_OCT = f"{PORTAL}/viewPDF?recInvSeqUID=00000000-fake-0000-0000-000000000002"


def bill_text(period: str = "Oct 10 - Nov 10, 2026") -> str:
    """The synthetic bill, optionally for another period."""
    return load_fixture("bill.txt").replace("Oct 10 - Nov 10, 2026", period)


@pytest.fixture
def portal(session: FakeSession) -> Any:
    """A signed-in fake portal behind the integration's own client factory."""
    portal_routes(session)
    session.add("GET", DOWNLOAD, FakeResponse(200, body=CSV_HEADER.encode()))
    session.add("GET", PDF_NOV, FakeResponse(200, body=make_pdf(bill_text().splitlines())))
    session.add("GET", PDF_OCT, FakeResponse(200, body=make_pdf(bill_text("Sep 12 - Oct 9, 2026").splitlines())))
    with patch("custom_components.fortisbc.coordinator.async_create_clientsession", return_value=session):
        yield session


ENTRY_DATA = {"username": "user@example.com", "password": "s3cret", "account": "1234567"}


def mock_entry(**data: Any) -> Any:
    """A config entry for the fixture account."""
    return MockConfigEntry(
        domain="fortisbc", title="FortisBC gas (4567)", unique_id="1234567", data={**ENTRY_DATA, **data}
    )
