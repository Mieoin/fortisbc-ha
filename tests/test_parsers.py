"""Tests for the page parsers."""

from __future__ import annotations

from datetime import date

import pytest

from custom_components.fortisbc import parsers
from custom_components.fortisbc.models import Account

from .conftest import load_fixture

BASE = "https://accounts.fortisbc.com/hcl-axon.com~iem~cssweb/pages/account/account_details.xhtml"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Dec 2, 2026", date(2026, 12, 2)),
        ("Withdrawal on Sept. 30 2026", date(2026, 9, 30)),
        ("On December 1, 2026", date(2026, 12, 1)),
        ("no date", None),
        (None, None),
    ],
)
def test_parse_date(text: str | None, expected: date | None) -> None:
    assert parsers.parse_date(text) == expected


def test_parse_dmy() -> None:
    assert parsers.parse_dmy("14/03/2026") == date(2026, 3, 14)
    assert parsers.parse_dmy(" 1/2/2026 ") == date(2026, 2, 1)
    assert parsers.parse_dmy("2026-03-14") is None
    assert parsers.parse_dmy(None) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Oct 10 - Nov 10, 2026", (date(2026, 10, 10), date(2026, 11, 10))),
        ("Dec 12 - Jan 11, 2027", (date(2026, 12, 12), date(2027, 1, 11))),
        ("Dec 12, 2026 \u2013 Jan 11, 2027", (date(2026, 12, 12), date(2027, 1, 11))),
        ("Nov 2, 2026", None),
        (None, None),
    ],
)
def test_parse_period(text: str | None, expected: tuple[date, date] | None) -> None:
    assert parsers.parse_period(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$1,234.56", 1234.56),
        (" $0.00 ", 0.0),
        ("-$12.00", -12.0),
        ("$-12.00", -12.0),
        ("$101.06CR", -101.06),
        ("$7", 7.0),
        ("n/a", None),
        (None, None),
    ],
)
def test_parse_money(text: str | None, expected: float | None) -> None:
    assert parsers.parse_money(text) == expected


def test_to_float_and_portal_date() -> None:
    assert parsers.to_float("1,234.5") == 1234.5
    assert parsers.to_float(None) is None
    assert parsers.to_float("x") is None
    assert parsers.portal_date(date(2026, 3, 4)) == "Mar 4, 2026"


def test_form_fields() -> None:
    page = parsers.soup(
        "<form><input name='a' value='1'><input type='submit' name='go' value='Go'>"
        "<input type='submit' name='other' value='Other'><input type='checkbox' name='c' value='on'>"
        "<input type='radio' name='r' value='1'><input value='no name'><input name='blank'></form>"
    )
    assert parsers.form_fields(page.find("form")) == {"a": "1", "go": "Go", "blank": ""}


def test_page_kinds() -> None:
    assert parsers.is_logged_in(load_fixture("summary.html"))
    assert not parsers.is_logged_in(load_fixture("login_page.html"))
    assert parsers.is_glitch("https://www.fortisbc.com/ciam/we-are-sorry-there-has-been-a-glitch/")
    assert parsers.is_session_timeout("https://ciam.fortisbc.com/iam/im/timeout.jsp")
    assert not parsers.is_session_timeout("https://ciam.fortisbc.com/siteminderagent/forms/fbclogin.fcc?x=timeout")
    assert parsers.is_challenge("<html><title>Just a moment...</title>")
    assert parsers.is_challenge('<div class="g-recaptcha" data-sitekey="x"></div>')
    assert not parsers.is_challenge(load_fixture("login_page.html"))


def test_login_form() -> None:
    assert parsers.login_form(parsers.soup(load_fixture("login_page.html")))["id"] == "loginForm"
    other = parsers.soup("<form id='x'><input name='u'><input type='password' name='p'></form>")
    assert parsers.login_form(other)["id"] == "x"
    assert parsers.login_form(parsers.soup("<form><input name='u'></form>")) is None


def test_saml_form() -> None:
    assert parsers.saml_form(parsers.soup(load_fixture("saml_post.html"))) is not None
    assert parsers.saml_form(parsers.soup("<form><input name='SAMLResponse'></form>")) is None
    assert parsers.saml_form(parsers.soup("<p>none</p>")) is None


def test_code_form() -> None:
    page = parsers.soup(
        "<form id='pw'><input type='password' name='p'><input name='code'></form>"
        "<form id='c' action='/verify'><input type='hidden' name='state' value='s'>"
        "<input name='other'><input type='tel' name='verificationCode'></form>"
    )
    form, name = parsers.code_form(page)
    assert (form["id"], name) == ("c", "verificationCode")
    autocomplete = parsers.soup("<form><input name='x1' autocomplete='one-time-code'></form>")
    assert parsers.code_form(autocomplete)[1] == "x1"
    assert parsers.code_form(parsers.soup("<form><input name='nothing'></form>")) is None


def test_page_error() -> None:
    assert parsers.page_error(parsers.soup("<div class='error'> </div><p role='alert'>Bad  login</p>")) == "Bad login"
    assert parsers.page_error(parsers.soup("<p>fine</p>")) is None


def test_navigation_request() -> None:
    url, data = parsers.navigation_request(load_fixture("summary.html"), BASE, "paymentHistory")
    assert url == BASE
    assert data == {
        "navigation": "navigation",
        "javax.faces.ViewState": "_id101",
        "navigation:paymentHistory": "navigation:paymentHistory",
    }
    assert parsers.navigation_request("<html></html>", BASE, "x") is None


def test_a4j_request_defaults() -> None:
    url, data = parsers.a4j_request(load_fixture("summary.html"), BASE, "loadConsumpGraph")
    assert url == BASE + "?javax.portlet.faces.DirectLink=true"
    assert data == {
        "AJAXREQUEST": "_viewRoot",
        "graph1": "graph1",
        "javax.faces.ViewState": "_id101",
        "a": "",
        "b": "",
        "c": "0099999991",
        "d": "Mar 14, 2026",
        "e": "",
        "graph1:j_id232": "graph1:j_id232",
        "f": "0099999992",
        "g": "0099999993",
        "h": "000001234567",
    }


def test_a4j_request_positional() -> None:
    html = load_fixture("usage_history.html")
    _, data = parsers.a4j_request(html, BASE, "loadConsumpGraph", ("Jan 1, 2026", "Dec 2, 2026", "ABC"))
    assert data["param1XYZ"] == "Jan 1, 2026"
    assert data["param3XYZ"] == "ABC"
    assert data["cXYZ"] == "0099999991"
    assert data["consumptionHistory:j_id227"] == "consumptionHistory:j_id227"
    assert data["javax.faces.ViewState"] == "_id102"
    _, data = parsers.a4j_request(html, BASE, "loadConsumpGraph")
    assert data["param1XYZ"] == ""  # a bare argument that wasn't passed


def test_a4j_request_errors() -> None:
    with pytest.raises(ValueError, match="no nothing function"):
        parsers.a4j_request(load_fixture("summary.html"), BASE, "nothing")
    no_params = "f=function(a){A4J.AJAX.Submit('_viewRoot','g',null,{'actionUrl':'/x'"
    with pytest.raises(ValueError, match="no f function"):
        parsers.a4j_request(no_params, BASE, "f")
    no_state = no_params + ",'parameters':{'a':a||''} } )}"
    with pytest.raises(ValueError, match="no view state"):
        parsers.a4j_request(no_state, BASE, "f")


def test_js_literal() -> None:
    assert parsers.js_literal("{'a':'it\\'s \"x\"\\n','b':[1,null,true],\"c\":'\\t'}") == {
        "a": 'it\'s "x"\n',
        "b": [1, None, True],
        "c": "\t",
    }


def test_parse_a4j_data() -> None:
    data = parsers.parse_a4j_data(load_fixture("usage_a4j.xml"))
    assert data["consDetListCurrGraph"][0]["note"] == 'it\'s "quoted"\n'
    with pytest.raises(ValueError, match="no data"):
        parsers.parse_a4j_data("<html></html>")
    with pytest.raises(ValueError, match="unexpected"):
        parsers.parse_a4j_data('<span id="_ajax:data"><![CDATA[ [1] ]]></span>')


def test_parse_summary() -> None:
    summary = parsers.parse_summary(load_fixture("summary.html"))
    assert summary.account == "1234567"
    assert summary.balance == 123.45
    assert summary.last_bill_amount == 123.45
    assert summary.last_bill_due == date(2026, 12, 2)
    assert summary.pre_authorized is True
    assert summary.next_bill_date == date(2026, 12, 9)
    assert summary.last_payment_amount == 98.76
    assert summary.last_payment_date == date(2026, 11, 2)


def test_parse_summary_credit_and_gaps() -> None:
    html = (
        "<form id='summarySectionForm'><span class='text-ahead'>$12.00</span>"
        "<span class='text-success1'>CR</span>"
        "<div class='last-bill'><div>Due Jan 5, 2027</div></div>"
        "<div class='last-payment'><div>none yet</div></div></form>"
    )
    summary = parsers.parse_summary(html)
    assert summary.balance == -12.0
    assert summary.account is None
    assert summary.last_bill_amount is None
    assert summary.last_bill_due == date(2027, 1, 5)
    assert summary.pre_authorized is False
    assert summary.last_payment_amount is None
    assert summary.next_bill_date is None
    zero = parsers.parse_summary("<span class='text-ahead'>$0.00</span><span class='text-success1'>CR</span>")
    assert zero.balance == 0.0
    plain = parsers.parse_summary("<span class='text-ahead'>$5.00</span><span class='text-success1'></span>")
    assert plain.balance == 5.0
    assert parsers.parse_summary("<html></html>").balance is None


def test_parse_usage_periods() -> None:
    periods = parsers.parse_usage_periods(parsers.parse_a4j_data(load_fixture("usage_a4j.xml")))
    assert [(p.start, p.end, p.days, p.gj, p.avg_temp) for p in periods] == [
        (date(2026, 3, 14), date(2026, 4, 13), 31, 15.0, 3.0),
        (date(2026, 8, 13), date(2026, 9, 11), 30, 4.1, 12.0),
        (date(2026, 9, 12), date(2026, 10, 9), 28, 7.25, 9.0),
        (date(2026, 10, 10), date(2026, 11, 10), 32, 12.8, None),
    ]
    assert parsers.parse_usage_periods({}) == []


def test_parse_bill_history() -> None:
    bills, payments = parsers.parse_bill_history(load_fixture("bill_history.html"))
    assert [(b.start, b.end, b.amount, bool(b.pdf_url)) for b in bills] == [
        (date(2026, 8, 13), date(2026, 9, 11), 55.1, False),
        (date(2026, 9, 12), date(2026, 10, 9), 98.76, True),
        (date(2026, 10, 10), date(2026, 11, 10), 123.45, True),
    ]
    assert bills[-1].pdf_url.startswith("/hcl-axon.com~iem~cssweb/viewPDF?recInvSeqUID=")
    assert [(p.date, p.amount) for p in payments] == [(date(2026, 11, 2), 98.76), (date(2026, 12, 2), 123.45)]


def test_bill_history_filter_request() -> None:
    url, data = parsers.bill_history_filter_request(load_fixture("bill_history.html"), BASE, 24)
    assert url.endswith("/pages/billing/billpymthistory.xhtml")
    assert data["billPymtHistory:selectRecentPymtFilter"] == "-24"
    assert data["billPymtHistory:viewBillBtn"] == "Update"
    assert data["javax.faces.ViewState"] == "_id103"
    _, data = parsers.bill_history_filter_request(load_fixture("bill_history.html"), BASE, 36)
    assert data["billPymtHistory:selectRecentPymtFilter"] == "-24"  # the longest offered
    assert parsers.bill_history_filter_request("<html></html>", BASE, 24) is None
    no_select = "<form id='billPymtHistory'></form>"
    assert parsers.bill_history_filter_request(no_select, BASE, 24) is None
    no_ranges = (
        "<form id='billPymtHistory'><select name='billPymtHistory:selectRecentPymtFilter'>"
        "<option value='py'>x</option></select></form>"
    )
    assert parsers.bill_history_filter_request(no_ranges, BASE, 24) is None


def test_accounts() -> None:
    html = load_fixture("accounts.html")
    accounts = parsers.parse_accounts(html)
    assert accounts == [
        Account("1234567", "account_summary:acctSummaryGASCmdLnkActNum1"),
        Account("7654321", "account_summary:acctSummaryGASCmdLnkActNum2"),
    ]
    url, data = parsers.account_request(html, BASE, accounts[1])
    assert url.endswith("/multipleAccountSummary.xhtml")
    assert data["account_summary:acctSummaryGASCmdLnkActNum2"] == "account_summary:acctSummaryGASCmdLnkActNum2"
    assert data["javax.faces.ViewState"] == "_id104"
    assert parsers.account_request(html, BASE, Account("1")) is None
    assert parsers.account_request("<html></html>", BASE, accounts[0]) is None
    assert parsers.parse_accounts("<html></html>") == []


def test_download_params() -> None:
    html = load_fixture("usage_history.html")
    assert parsers.download_params(html) == {
        "contractNumber": "0099999991",
        "moveinDate": "Mar 14, 2026",
        "moveOutDate": "",
        "instlNumber": "0099999994",
    }
    assert parsers.move_in_date(html) == date(2026, 3, 14)
    assert parsers.download_params("<html></html>") is None
    assert parsers.move_in_date("<html></html>") is None


def test_parse_interval_csv() -> None:
    header = "Serial No,Register,Date,FromTime,ToTime,Value,Unit,Calorific Value,Profile,\n"
    assert parsers.parse_interval_csv(header) == []
    rows = parsers.parse_interval_csv(header + "X1,1,2027-01-01,00:00,01:00,0.012,GJ,1,H,\n,,,,,,,,,\n")
    assert rows == [
        {
            "Serial No": "X1",
            "Register": "1",
            "Date": "2027-01-01",
            "FromTime": "00:00",
            "ToTime": "01:00",
            "Value": "0.012",
            "Unit": "GJ",
            "Calorific Value": "1",
            "Profile": "H",
        }
    ]
