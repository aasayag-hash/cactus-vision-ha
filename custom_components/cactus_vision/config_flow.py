"""Config flow: manual (URL) o automático por descubrimiento del add-on vía Supervisor."""
from __future__ import annotations

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigFlow
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_URL, DOMAIN

try:  # HA >= 2025.1
    from homeassistant.helpers.service_info.hassio import HassioServiceInfo
except ImportError:  # versiones anteriores
    from homeassistant.components.hassio import HassioServiceInfo


class CactusVisionFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._url: str | None = None
        self._addon = "Cactus Vision"

    async def _check(self, url: str) -> bool:
        try:
            session = async_get_clientsession(self.hass)
            async with session.get(f"{url.rstrip('/')}/api/stats", timeout=aiohttp.ClientTimeout(total=8)) as r:
                return r.status == 200
        except Exception:
            return False

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors = {}
        if user_input is not None:
            url = user_input[CONF_URL].rstrip("/")
            if await self._check(url):
                return self.async_create_entry(title="Cactus Vision", data={CONF_URL: url})
            errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_URL, default=self._url or "http://"): str}),
            errors=errors,
        )

    async def async_step_hassio(self, discovery_info: HassioServiceInfo):
        cfg = discovery_info.config
        self._url = f"http://{cfg['host']}:{cfg['port']}"
        self._addon = discovery_info.name
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured(updates={CONF_URL: self._url})
        return await self.async_step_hassio_confirm()

    async def async_step_hassio_confirm(self, user_input=None):
        if user_input is not None:
            if await self._check(self._url):
                return self.async_create_entry(title="Cactus Vision", data={CONF_URL: self._url})
            return self.async_abort(reason="cannot_connect")
        return self.async_show_form(step_id="hassio_confirm", description_placeholders={"addon": self._addon})
