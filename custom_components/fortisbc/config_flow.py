"""Config flow for FortisBC: sign in, a verification code if FortisBC asks, the account, reauth."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import probatio as vol

from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    FortisBCAuthError,
    FortisBCClient,
    FortisBCCodeRequired,
    FortisBCConnectionError,
    FortisBCError,
)
from .const import CONF_ACCOUNT, DOMAIN, NAME
from .coordinator import create_client

_LOGGER = logging.getLogger(__name__)

CONF_CODE = "code"

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
        ),
    }
)
REAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
        ),
    }
)
CODE_SCHEMA = vol.Schema({vol.Required(CONF_CODE): TextSelector(TextSelectorConfig(autocomplete="one-time-code"))})


def entry_title(account: str) -> str:
    """Title of an entry: the account's last digits only."""
    return f"{NAME} gas ({account[-4:]})"


class FortisBCConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add a FortisBC natural gas account."""

    VERSION = 1

    def __init__(self) -> None:
        """Start a flow."""
        self._client: FortisBCClient | None = None
        self._username = ""
        self._password = ""
        self._accounts: list[str] = []

    async def _async_close(self) -> None:
        if self._client is not None:
            await self._client.async_close()
            self._client = None

    async def _async_sign_in(self) -> str | None:
        """Sign in with the flow's credentials. Returns an error key, 'code', or None on success."""
        await self._async_close()
        account = self._reauth_entry_data().get(CONF_ACCOUNT) if self.source == SOURCE_REAUTH else None
        self._client = create_client(self.hass, self._username, self._password, account)
        try:
            await self._client.async_login()
        except FortisBCCodeRequired:
            return CONF_CODE
        except FortisBCAuthError:
            return "invalid_auth"
        except FortisBCConnectionError:
            return "cannot_connect"
        except FortisBCError as err:
            _LOGGER.warning("FortisBC sign-in failed: %s", err)
            return "portal_error"
        except Exception:
            _LOGGER.exception("Unexpected error signing in to FortisBC")
            return "unknown"
        return None

    def _reauth_entry_data(self) -> Mapping[str, Any]:
        return self._get_reauth_entry().data

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the Account Online username and password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._username = user_input[CONF_USERNAME].strip()
            self._password = user_input[CONF_PASSWORD]
            error = await self._async_sign_in()
            if error == CONF_CODE:
                return await self.async_step_verify()
            if error is None:
                return await self._async_signed_in()
            errors["base"] = error
            await self._async_close()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, {CONF_USERNAME: self._username}),
            errors=errors,
        )

    async def async_step_verify(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the code FortisBC emailed."""
        errors: dict[str, str] = {}
        if user_input is not None:
            assert self._client is not None
            try:
                await self._client.async_submit_code(user_input[CONF_CODE])
            except FortisBCCodeRequired:
                errors["base"] = "invalid_code"
            except FortisBCAuthError:
                errors["base"] = "invalid_auth"
            except FortisBCConnectionError:
                errors["base"] = "cannot_connect"
            except FortisBCError as err:
                _LOGGER.warning("FortisBC verification failed: %s", err)
                errors["base"] = "portal_error"
            else:
                return await self._async_signed_in()
        return self.async_show_form(step_id="verify", data_schema=CODE_SCHEMA, errors=errors)

    async def _async_signed_in(self) -> ConfigFlowResult:
        """After a successful sign-in: finish reauth, or pick the account to add."""
        assert self._client is not None
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            await self._async_close()
            return self.async_update_reload_and_abort(entry, data_updates={CONF_PASSWORD: self._password})
        try:
            accounts = [account.number for account in await self._client.async_get_accounts()]
        except FortisBCError as err:
            _LOGGER.warning("Could not list the FortisBC accounts: %s", err)
            await self._async_close()
            return self.async_abort(reason="portal_error")
        await self._async_close()
        configured = {entry.unique_id for entry in self._async_current_entries(include_ignore=False)}
        self._accounts = [account for account in accounts if account not in configured]
        if not self._accounts:
            return self.async_abort(reason="already_configured" if accounts else "no_accounts")
        if len(self._accounts) == 1:
            return await self._async_create(self._accounts[0])
        return await self.async_step_account()

    async def async_step_account(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose one of several accounts on the login."""
        if user_input is not None:
            return await self._async_create(user_input[CONF_ACCOUNT])
        return self.async_show_form(
            step_id="account",
            data_schema=vol.Schema(
                {vol.Required(CONF_ACCOUNT): SelectSelector(SelectSelectorConfig(options=self._accounts))}
            ),
        )

    async def _async_create(self, account: str) -> ConfigFlowResult:
        await self.async_set_unique_id(account)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=entry_title(account),
            data={CONF_USERNAME: self._username, CONF_PASSWORD: self._password, CONF_ACCOUNT: account},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """FortisBC no longer accepts the saved password."""
        self._username = entry_data[CONF_USERNAME]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the password again."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._password = user_input[CONF_PASSWORD]
            error = await self._async_sign_in()
            if error == CONF_CODE:
                return await self.async_step_verify()
            if error is None:
                return await self._async_signed_in()
            errors["base"] = error
            await self._async_close()
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={"username": self._username},
        )
