"""Tests for the Account Online client."""

from __future__ import annotations

from datetime import date

import aiohttp
import pytest
from yarl import URL

from custom_components.fortisbc.api import (
    DOWNLOAD_URL,
    FortisBCAuthError,
    FortisBCClient,
    FortisBCCodeRequired,
    FortisBCConnectionError,
    FortisBCPortalError,
)
from custom_components.fortisbc.models import BillEntry

from .conftest import (
    ASSERTION_URL,
    FORM_URL,
    IDP_URL,
    LOGIN_URL,
    PORTAL,
    SUMMARY_URL,
    FakeResponse,
    FakeSession,
    load_fixture,
    page,
    portal_post,
    portal_routes,
    redirect,
    sign_in_routes,
)

CODE_PAGE = (
    "<html><form id='verify' action='/verify'><input type='hidden' name='state' value='s1'>"
    "<input type='text' name='verificationCode'></form></html>"
)


def client(session: FakeSession, account: str | None = None) -> FortisBCClient:
    return FortisBCClient(session, "user@example.com", "s3cret (pw)", account)  # type: ignore[arg-type]


async def test_login(session: FakeSession) -> None:
    sign_in_routes(session)
    await client(session).async_login()

    (credentials,) = session.posted(FORM_URL)
    assert credentials["user"] == "user@example.com"
    assert credentials["password"] == credentials["password_text"] == "s3cret (pw)"
    assert credentials["smenc"] == "UTF-8"
    assert credentials["loginForm:login_login_btn"] == "Account login"
    assert "smsavecreds" not in credentials
    assert "showPassword" not in credentials
    (assertion,) = session.posted(f"{PORTAL}/sso/AOConsumerService")
    assert assertion == {"SAMLResponse": "ZmFrZS1hc3NlcnRpb24=", "RelayState": "fake-relay-state"}
    # The signed SAML redirect went out byte for byte
    idp = next(url for _, url, _ in session.calls if "SAMLRequest" in str(url))
    assert isinstance(idp, URL)
    assert idp.raw_query_string == IDP_URL.split("?", 1)[1]
    # The portal's plain-http redirect was upgraded
    assert not [url for _, url, _ in session.calls if str(url).startswith("http://")]
    assert str(session.calls[-1][1]) == SUMMARY_URL


async def test_login_form_action(session: FakeSession) -> None:
    sign_in_routes(session)
    form = load_fixture("login_page.html").replace('<form id="loginForm"', '<form id="loginForm" action="/login.do"')
    form = form.replace('name="password_text"', 'name="other_text"')
    session.add("GET", FORM_URL, FakeResponse(200, form))
    # A 307 keeps the method and the form data
    session.add("POST", "https://ciam.fortisbc.com/login.do", redirect("/login2.do", 307))
    session.add("POST", "https://ciam.fortisbc.com/login2.do", redirect(ASSERTION_URL))
    await client(session).async_login()
    (posted,) = session.posted("https://ciam.fortisbc.com/login2.do")
    assert posted == session.posted("https://ciam.fortisbc.com/login.do")[0]
    assert "password_text" not in posted
    assert posted["other_text"] == ""


async def test_login_form_changed(session: FakeSession) -> None:
    sign_in_routes(session)
    session.add("GET", FORM_URL, FakeResponse(200, "<form id='loginForm'><input name='x'></form>"))
    with pytest.raises(FortisBCPortalError, match="login form changed"):
        await client(session).async_login()


async def test_wrong_password(session: FakeSession) -> None:
    sign_in_routes(session)
    session.add("POST", FORM_URL, redirect(FORM_URL + "&SMAUTHREASON=7"))
    with pytest.raises(FortisBCAuthError):
        await client(session).async_login()


async def test_verification_code(session: FakeSession) -> None:
    sign_in_routes(session)
    session.add("POST", FORM_URL, FakeResponse(200, CODE_PAGE))
    session.add("POST", "https://ciam.fortisbc.com/verify", FakeResponse(200, CODE_PAGE), redirect(ASSERTION_URL))
    api = client(session)
    with pytest.raises(FortisBCCodeRequired) as err:
        await api.async_login()
    assert not err.value.rejected
    with pytest.raises(FortisBCCodeRequired) as err:
        await api.async_submit_code(" 111111 ")
    assert err.value.rejected
    await api.async_submit_code("222222")
    assert session.posted("https://ciam.fortisbc.com/verify") == [
        {"state": "s1", "verificationCode": "111111"},
        {"state": "s1", "verificationCode": "222222"},
    ]
    with pytest.raises(FortisBCPortalError, match="no verification code"):
        await api.async_submit_code("333333")


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (redirect("https://www.fortisbc.com/ciam/we-are-sorry-there-has-been-a-glitch/"), "reported an error"),
        (FakeResponse(200, "<html><title>Just a moment...</title></html>"), "human check"),
        (FakeResponse(200, "<html><p>Maintenance</p></html>"), "unexpected page"),
    ],
)
async def test_sign_in_stops(session: FakeSession, answer: FakeResponse, message: str) -> None:
    sign_in_routes(session)
    session.add("GET", "https://www.fortisbc.com/", FakeResponse(200, "sorry"))
    session.add("GET", ASSERTION_URL, answer)
    with pytest.raises(FortisBCPortalError, match=message):
        await client(session).async_login()


async def test_sign_in_loop(session: FakeSession) -> None:
    sign_in_routes(session)
    session.add("POST", f"{PORTAL}/sso/AOConsumerService", page("saml_post.html"))
    with pytest.raises(FortisBCPortalError, match="did not finish"):
        await client(session).async_login()


async def test_too_many_redirects(session: FakeSession) -> None:
    session.add("GET", LOGIN_URL, redirect(LOGIN_URL))
    with pytest.raises(FortisBCPortalError, match="too many redirects"):
        await client(session).async_login()


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (FakeResponse(503, "busy"), FortisBCConnectionError),
        (FakeResponse(404, "gone"), FortisBCPortalError),
        (aiohttp.ClientConnectionError("down"), FortisBCConnectionError),
        (TimeoutError(), FortisBCConnectionError),
    ],
)
async def test_http_errors(session: FakeSession, answer: object, error: type[Exception]) -> None:
    session.add("GET", LOGIN_URL, answer)  # type: ignore[arg-type]
    with pytest.raises(error):
        await client(session).async_login()


async def test_summary_live_session(session: FakeSession) -> None:
    portal_routes(session)
    summary = await client(session).async_get_summary()
    assert summary.account == "1234567"
    assert summary.balance == 123.45
    assert [method for method, _, _ in session.calls] == ["GET"]


async def test_summary_signs_in(session: FakeSession) -> None:
    sign_in_routes(session)
    session.add("GET", SUMMARY_URL, redirect(LOGIN_URL), page("summary.html"))
    summary = await client(session).async_get_summary()
    assert summary.last_payment_amount == 98.76
    assert len(session.posted(FORM_URL)) == 1


async def test_summary_after_idle_timeout(session: FakeSession) -> None:
    """FortisBC ended the idle session: its timeout page, then a fresh sign-in with no old cookies."""
    sign_in_routes(session)
    timeout = "https://ciam.fortisbc.com/iam/im/timeout.jsp"
    session.add("GET", timeout, FakeResponse(200, "<html><p>Your session has timed out.</p></html>"))
    session.add("GET", SUMMARY_URL, redirect(timeout), page("summary.html"))
    assert (await client(session).async_get_summary()).account == "1234567"
    assert session.cookie_jar.cleared == 1
    assert len(session.posted(FORM_URL)) == 1


async def test_summary_reopened_after_sign_in(session: FakeSession) -> None:
    """Signed in, but the portal opened another page: the summary is opened again."""
    sign_in_routes(session)
    session.add("GET", SUMMARY_URL, redirect(LOGIN_URL), page("bill_history.html"), page("summary.html"))
    assert (await client(session).async_get_summary()).account == "1234567"


async def test_summary_not_reopened(session: FakeSession) -> None:
    sign_in_routes(session)
    session.add("GET", SUMMARY_URL, redirect(LOGIN_URL), page("bill_history.html"), page("login_page.html"))
    with pytest.raises(FortisBCPortalError, match="did not open"):
        await client(session).async_get_summary()


async def test_summary_layout_changed(session: FakeSession) -> None:
    session.add("GET", SUMMARY_URL, FakeResponse(200, "<form id='userinfi_logout_form'></form>"))
    with pytest.raises(FortisBCPortalError, match="summary page changed"):
        await client(session).async_get_summary()


async def test_accounts(session: FakeSession) -> None:
    portal_routes(session)
    accounts = await client(session).async_get_accounts()
    assert [a.number for a in accounts] == ["1234567", "7654321"]


async def test_accounts_not_listed(session: FakeSession) -> None:
    portal_routes(session)
    session.add("POST", SUMMARY_URL, page("summary.html"))  # no accounts summary for this login
    assert [a.number for a in await client(session).async_get_accounts()] == ["1234567"]


async def test_select_account(session: FakeSession) -> None:
    portal_routes(session)
    api = client(session, "07654321")
    assert (await api.async_get_summary()).account == "7654321"
    assert session.posted(f"{PORTAL}/pages/account/multipleAccountSummary.xhtml")
    assert api.account == "07654321"
    api.account = None
    assert api.account is None


async def test_select_account_missing(session: FakeSession) -> None:
    portal_routes(session)
    with pytest.raises(FortisBCPortalError, match="not listed"):
        await client(session, "5555555").async_get_summary()


async def test_select_account_refused(session: FakeSession) -> None:
    portal_routes(session)
    session.add("POST", f"{PORTAL}/pages/account/multipleAccountSummary", page("summary.html"))
    with pytest.raises(FortisBCPortalError, match="could not open the configured account"):
        await client(session, "7654321").async_get_summary()


async def test_usage(session: FakeSession) -> None:
    portal_routes(session)
    periods = await client(session).async_get_usage(date(2025, 1, 1), date(2026, 12, 2))
    assert [p.gj for p in periods] == [15.0, 4.1, 7.25, 12.8]
    (a4j,) = [data for data in session.posted(PORTAL) if data and "AJAXREQUEST" in data]
    assert a4j["param1XYZ"] == "Mar 14, 2026"  # not before the move-in date
    assert a4j["param2XYZ"] == "Dec 2, 2026"
    assert a4j["param3XYZ"] == "ABC"


async def test_usage_bad_answer(session: FakeSession) -> None:
    portal_routes(session)
    session.add("POST", f"{PORTAL}/pages/account/consumtionHis.xhtml?", FakeResponse(200, "<html/>"))
    with pytest.raises(FortisBCPortalError, match="usage history"):
        await client(session).async_get_usage(date(2026, 1, 1), date(2026, 12, 2))


async def test_interval_rows(session: FakeSession) -> None:
    portal_routes(session)
    header = "Serial No,Register,Date,FromTime,ToTime,Value,Unit,Calorific Value,Profile,\n"
    session.add("GET", DOWNLOAD_URL, FakeResponse(200, body=header.encode()))
    api = client(session)
    assert await api.async_get_interval_rows(date(2026, 3, 14), date(2026, 12, 2)) == []
    url = str(session.calls[-1][1])
    assert "cnsmpHistoryType=daily" in url
    assert "frmdate=Mar%2014%2C%202026" in url
    assert "contractNumber=0099999991" in url
    # A second call reuses the usage page
    await api.async_get_usage(date(2026, 1, 1), date(2026, 12, 2))
    calls = len(session.calls)
    await api.async_get_interval_rows(date(2026, 3, 14), date(2026, 12, 2))
    assert len(session.calls) == calls + 1


async def test_interval_rows_not_offered(session: FakeSession) -> None:
    portal_routes(session)
    session.add("POST", SUMMARY_URL, page("summary.html"))
    with pytest.raises(FortisBCPortalError, match="not offered"):
        await client(session).async_get_interval_rows(date(2026, 3, 14), date(2026, 12, 2))


async def test_bill_history(session: FakeSession) -> None:
    portal_routes(session)
    bills, payments = await client(session).async_get_bill_history(24)
    assert len(bills) == 3
    assert len(payments) == 2
    filters = [d for d in session.posted(PORTAL) if d and "billPymtHistory:selectRecentPymtFilter" in d]
    assert filters[0]["billPymtHistory:selectRecentPymtFilter"] == "-24"


async def test_bill_history_filter_lost_session(session: FakeSession) -> None:
    """The filtered page signs out: the unfiltered list is used."""
    portal_routes(session)
    session.add("POST", f"{PORTAL}/pages/billing/billpymthistory.xhtml", page("login_page.html"))
    bills, _ = await client(session).async_get_bill_history(24)
    assert len(bills) == 3


async def test_bill_history_without_filter(session: FakeSession) -> None:
    portal_routes(session)
    session.add("POST", SUMMARY_URL, FakeResponse(200, "<form id='userinfi_logout_form'></form><table></table>"))
    assert await client(session).async_get_bill_history(24) == ([], [])


async def test_navigation_signs_in_again(session: FakeSession) -> None:
    """The session ended between two requests: sign in again and follow the link."""
    sign_in_routes(session)
    session.add("POST", f"{PORTAL}/pages/", portal_routes_post := _portal_after_login())
    session.add("GET", SUMMARY_URL, page("summary.html"), redirect(LOGIN_URL), page("summary.html"))
    api = client(session)
    await api.async_get_summary()
    bills, _ = await api.async_get_bill_history(24)
    assert len(bills) == 3
    assert portal_routes_post.calls >= 2
    assert len(session.posted(FORM_URL)) == 1


class _portal_after_login:
    """First menu link answers with the login page (session over), then works."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, url: str, data: dict[str, str] | None) -> FakeResponse:
        self.calls += 1
        if self.calls == 1:
            return page("login_page.html")
        return portal_post(url, data)


async def test_navigation_without_menu(session: FakeSession) -> None:
    """The current page has no menu: the summary is opened first."""
    portal_routes(session)
    api = client(session)
    session.add("GET", SUMMARY_URL, FakeResponse(200, "<form id='userinfi_logout_form'></form>"), page("summary.html"))
    bills, _ = await api.async_get_bill_history(24)
    assert len(bills) == 3


async def test_navigation_fails(session: FakeSession) -> None:
    portal_routes(session)
    session.add("POST", SUMMARY_URL, page("login_page.html"))
    with pytest.raises(FortisBCPortalError, match="could not open the paymentHistory page"):
        await client(session).async_get_bill_history(24)


async def test_navigation_no_menu_at_all(session: FakeSession) -> None:
    session.add("GET", SUMMARY_URL, FakeResponse(200, "<form id='userinfi_logout_form'></form>Account number: 1"))
    with pytest.raises(FortisBCPortalError, match="could not open"):
        await client(session).async_get_bill_history(24)


async def test_bill_pdf(session: FakeSession, bill_pdf: bytes) -> None:
    session.add("GET", f"{PORTAL}/viewPDF?recInvSeqUID=1", FakeResponse(200, body=bill_pdf))
    session.add("GET", f"{PORTAL}/viewPDF?recInvSeqUID=2", FakeResponse(200, "<html>error</html>"))
    api = client(session)
    bill = BillEntry(date(2026, 10, 10), date(2026, 11, 10), 1.0, "/hcl-axon.com~iem~cssweb/viewPDF?recInvSeqUID=1")
    assert await api.async_get_bill_pdf(bill) == bill_pdf
    with pytest.raises(FortisBCPortalError, match="did not return a PDF"):
        await api.async_get_bill_pdf(
            BillEntry(bill.start, bill.end, 1.0, "/hcl-axon.com~iem~cssweb/viewPDF?recInvSeqUID=2")
        )
    with pytest.raises(FortisBCPortalError, match="no PDF"):
        await api.async_get_bill_pdf(BillEntry(bill.start, bill.end, 1.0))


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (FakeResponse(500, "x"), FortisBCConnectionError),
        (FakeResponse(403, "x"), FortisBCPortalError),
        (aiohttp.ClientPayloadError("cut"), FortisBCConnectionError),
    ],
)
async def test_bill_pdf_errors(session: FakeSession, answer: object, error: type[Exception]) -> None:
    session.add("GET", f"{PORTAL}/viewPDF", answer)  # type: ignore[arg-type]
    with pytest.raises(error):
        await client(session).async_get_bill_pdf(
            BillEntry(date(2026, 10, 10), date(2026, 11, 10), 1.0, "/hcl-axon.com~iem~cssweb/viewPDF?x=1")
        )


async def test_close(session: FakeSession) -> None:
    await client(session).async_close()
    assert session.closed
