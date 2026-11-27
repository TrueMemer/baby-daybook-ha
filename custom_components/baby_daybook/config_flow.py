"""Set up Baby Daybook from the Home Assistant UI."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import DaybookApi
from .auth import ApiError, AuthError, CallbackError, FirebaseAuth, GoogleLogin
from .const import (
    CONF_FEEDING_SIDE,
    CONF_POLL_INTERVAL,
    CONF_REFRESH_TOKEN,
    DEFAULT_FEEDING_SIDE,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    SIDES,
)

GOOGLE_SCHEMA = vol.Schema(
    {
        vol.Required("callback_url"): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)
EMAIL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL)
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)
TOKEN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_REFRESH_TOKEN): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)


class BabyDaybookConfigFlow(ConfigFlow, domain=DOMAIN):
    """Authenticate an existing account, with Google listed first."""

    VERSION = 1
    _google: GoogleLogin | None = None

    @callback
    @staticmethod
    def async_get_options_flow(config_entry) -> DaybookOptionsFlow:
        return DaybookOptionsFlow()

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="user", menu_options=["google", "email", "token"]
        )

    async def async_step_reauth(self, entry_data) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="reauth", menu_options=["google", "email", "token"]
        )

    def _auth(self, refresh_token: str = "") -> FirebaseAuth:
        return FirebaseAuth(
            async_get_clientsession(self.hass), refresh_token=refresh_token
        )

    async def async_step_google(self, user_input=None) -> ConfigFlowResult:
        error = None
        if user_input is not None and self._google:
            try:
                auth = self._auth()
                callback_url = user_input["callback_url"]
                await auth.finish_google(self._google, callback_url)
                return await self._complete(auth)
            except CallbackError:
                error = "invalid_callback"
            except AuthError:
                error = "google_auth_failed"
            except ApiError:
                error = "cannot_connect"

        try:
            self._google = await self._auth().start_google()
        except ApiError:
            return self.async_abort(reason="google_unavailable")
        return self.async_show_form(
            step_id="google",
            data_schema=GOOGLE_SCHEMA,
            description_placeholders={"url": self._google.url},
            errors={"base": error} if error else {},
        )

    async def async_step_email(self, user_input=None) -> ConfigFlowResult:
        error = None
        if user_input is not None:
            try:
                auth = self._auth()
                await auth.sign_in(
                    user_input[CONF_EMAIL].strip(), user_input[CONF_PASSWORD]
                )
                return await self._complete(auth)
            except AuthError:
                error = "invalid_auth"
            except ApiError:
                error = "cannot_connect"
        return self.async_show_form(
            step_id="email",
            data_schema=EMAIL_SCHEMA,
            errors={"base": error} if error else {},
        )

    async def async_step_token(self, user_input=None) -> ConfigFlowResult:
        error = None
        if user_input is not None:
            try:
                auth = self._auth(user_input[CONF_REFRESH_TOKEN].strip())
                await auth.access_token()
                return await self._complete(auth)
            except AuthError:
                error = "invalid_auth"
            except ApiError:
                error = "cannot_connect"
        return self.async_show_form(
            step_id="token",
            data_schema=TOKEN_SCHEMA,
            errors={"base": error} if error else {},
        )

    async def _complete(self, auth: FirebaseAuth) -> ConfigFlowResult:
        data = {CONF_REFRESH_TOKEN: auth.refresh_token}
        reauth = self._get_reauth_entry() if self.source == "reauth" else None
        if reauth and reauth.unique_id != auth.user_id:
            return self.async_abort(reason="wrong_account")
        await self.async_set_unique_id(auth.user_id)
        if reauth is None:
            self._abort_if_unique_id_configured()
        if not await DaybookApi(auth).babies():
            return self.async_abort(reason="no_babies")
        if reauth:
            return self.async_update_reload_and_abort(reauth, data=data)
        return self.async_create_entry(title="Baby Daybook", data=data)


class DaybookOptionsFlow(OptionsFlowWithReload):
    """Set the refresh interval and the default breastfeeding side."""

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    **user_input,
                    CONF_POLL_INTERVAL: int(user_input[CONF_POLL_INTERVAL]),
                },
            )
        options = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_POLL_INTERVAL,
                        default=options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=60,
                            max=1800,
                            step=30,
                            mode="box",
                            unit_of_measurement="s",
                        )
                    ),
                    vol.Required(
                        CONF_FEEDING_SIDE,
                        default=options.get(CONF_FEEDING_SIDE, DEFAULT_FEEDING_SIDE),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=list(SIDES), translation_key="feeding_side"
                        )
                    ),
                }
            ),
        )
