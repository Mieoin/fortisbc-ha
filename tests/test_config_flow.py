"""Tests for the config flow."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.fortisbc.api import FortisBCClient
from custom_components.fortisbc.const import DOMAIN

from .conftest import (
    ASSERTION_URL,
    FORM_URL,
    LOGIN_URL,
    SUMMARY_URL,
    FakeResponse,
    FakeSession,
    mock_entry,
    page,
    redirect,
    sign_in_routes,
)

USER = {"username": " user@example.com ", "password": "s3cret"}
CODE_PAGE = (
    "<form action='/verify'><input type='hidden' name='s' value='1'><input type='text' name='verificationCode'></form>"
)
VERIFY = "https://ciam.fortisbc.com/verify"


@pytest.fixture
def portal_flow(portal: FakeSession) -> Iterator[FakeSession]:
    """The fake portal with the sign-in pages, and entry setup stubbed out."""
    sign_in_routes(portal)
    portal.add("GET", SUMMARY_URL, page("summary.html"))
    with patch("custom_components.fortisbc.async_setup_entry", return_value=True):
        yield portal


async def _start(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


async def test_two_accounts(hass: HomeAssistant, portal_flow: FakeSession) -> None:
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "account"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"account": "7654321"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "FortisBC gas (4321)"
    assert result["data"] == {"username": "user@example.com", "password": "s3cret", "account": "7654321"}
    assert result["result"].unique_id == "7654321"
    assert portal_flow.closed


async def test_single_account_left(hass: HomeAssistant, portal_flow: FakeSession) -> None:
    mock_entry().add_to_hass(hass)  # 1234567 is set up already
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["account"] == "7654321"


async def test_all_accounts_configured(hass: HomeAssistant, portal_flow: FakeSession) -> None:
    mock_entry().add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, unique_id="7654321", data={}).add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_no_accounts(hass: HomeAssistant, portal_flow: FakeSession) -> None:
    with patch.object(FortisBCClient, "async_get_accounts", AsyncMock(return_value=[])):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_accounts"


async def test_accounts_not_readable(hass: HomeAssistant, portal_flow: FakeSession) -> None:
    portal_flow.add("POST", SUMMARY_URL, page("login_page.html"))
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "portal_error"


@pytest.mark.parametrize(
    ("route", "answer", "error"),
    [
        (("POST", FORM_URL), page("login_page.html"), "invalid_auth"),
        (("GET", LOGIN_URL), FakeResponse(503, "busy"), "cannot_connect"),
        (("GET", ASSERTION_URL), redirect("https://www.fortisbc.com/ciam/we-are-sorry/"), "portal_error"),
    ],
)
async def test_sign_in_errors(
    hass: HomeAssistant, portal_flow: FakeSession, route: tuple[str, str], answer: FakeResponse, error: str
) -> None:
    portal_flow.add("GET", "https://www.fortisbc.com/", FakeResponse(200, "sorry"))
    portal_flow.add(*route, answer)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    # Fixed: the next try works
    portal_flow.routes.pop(0)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["step_id"] == "account"


async def test_unexpected_error(hass: HomeAssistant, portal_flow: FakeSession) -> None:
    with patch.object(FortisBCClient, "async_login", AsyncMock(side_effect=RuntimeError("boom"))):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["errors"] == {"base": "unknown"}


async def test_verification_code(hass: HomeAssistant, portal_flow: FakeSession) -> None:
    portal_flow.add("POST", FORM_URL, FakeResponse(200, CODE_PAGE))
    portal_flow.add(
        "POST",
        VERIFY,
        FakeResponse(200, CODE_PAGE),  # wrong code
        page("login_page.html"),  # code accepted, password refused
        FakeResponse(503, "busy"),
        FakeResponse(200, "<html>odd</html>"),
        redirect(ASSERTION_URL),
    )
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["step_id"] == "verify"
    for error in ("invalid_code", "invalid_auth", "cannot_connect", "portal_error"):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "123456"})
        assert result["errors"] == {"base": error}
        # After a refusal FortisBC shows the code form again; keep the client's form for the retry
        portal_flow.add("POST", FORM_URL, FakeResponse(200, CODE_PAGE))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "654321"})
    assert result["step_id"] == "account"


async def test_reauth(hass: HomeAssistant, portal_flow: FakeSession) -> None:
    entry = mock_entry(password="old")
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["username"] == "user@example.com"

    portal_flow.add("POST", FORM_URL, page("login_page.html"))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "wrong"})
    assert result["errors"] == {"base": "invalid_auth"}

    portal_flow.routes.pop(0)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "new"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new"
    assert entry.data["account"] == "1234567"


async def test_reauth_with_code(hass: HomeAssistant, portal_flow: FakeSession) -> None:
    entry = mock_entry(password="old")
    entry.add_to_hass(hass)
    portal_flow.add("POST", FORM_URL, FakeResponse(200, CODE_PAGE))
    portal_flow.add("POST", VERIFY, redirect(ASSERTION_URL))
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "new"})
    assert result["step_id"] == "verify"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "123456"})
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new"
