"""Integración Cactus Vision: entidades nativas a partir del add-on (API REST + WebSocket)."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_URL, DOMAIN, EVENT_DETECTION, PLATFORMS, SCAN_INTERVAL_S

_LOGGER = logging.getLogger(__name__)


class CactusCoordinator(DataUpdateCoordinator[dict]):
    """Mantiene {key: source} con el último resultado de cada fuente."""

    def __init__(self, hass: HomeAssistant, url: str) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=timedelta(seconds=SCAN_INTERVAL_S))
        self.url = url.rstrip("/")
        self.session = async_get_clientsession(hass)
        self._ws_task: asyncio.Task | None = None

    async def _async_update_data(self) -> dict:
        try:
            async with self.session.get(f"{self.url}/api/state", timeout=aiohttp.ClientTimeout(total=10)) as r:
                r.raise_for_status()
                data = await r.json()
        except Exception as err:
            raise UpdateFailed(f"No se pudo leer el add-on: {err}") from err
        return {s["key"]: s for s in data["sources"]}

    async def request(self, method: str, path: str, **kw):
        async with self.session.request(method, f"{self.url}{path}", timeout=aiohttp.ClientTimeout(total=15), **kw) as r:
            body = await r.json(content_type=None)
            if r.status >= 400:
                raise ValueError(body.get("detail") if isinstance(body, dict) else body)
            return body

    async def fetch_image(self, key: str) -> bytes | None:
        try:
            async with self.session.get(f"{self.url}/api/results/{key}/annotated.jpg",
                                        timeout=aiohttp.ClientTimeout(total=10)) as r:
                return await r.read() if r.status == 200 else None
        except Exception:
            return None

    def start_ws(self) -> None:
        self._ws_task = self.hass.async_create_background_task(self._ws_loop(), f"{DOMAIN}_ws")

    async def stop_ws(self) -> None:
        if self._ws_task:
            self._ws_task.cancel()

    async def _ws_loop(self) -> None:
        ws_url = self.url.replace("http://", "ws://").replace("https://", "wss://") + "/ws/events"
        while True:
            try:
                async with self.session.ws_connect(ws_url, heartbeat=30) as ws:
                    _LOGGER.debug("WebSocket conectado a %s", ws_url)
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            self._handle(json.loads(msg.data))
                        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                            break
            except asyncio.CancelledError:
                raise
            except Exception as err:
                _LOGGER.debug("WebSocket caído (%s), reintento en 10s", err)
            await asyncio.sleep(10)

    def _handle(self, msg: dict) -> None:
        if msg.get("type") != "result":
            return
        res = msg["data"]
        key = res["key"]
        res.pop("frame_b64", None)
        data = dict(self.data or {})
        if key not in data:  # fuente nueva (p.ej. cámara de Frigate): refrescar lista completa
            self.hass.async_create_task(self.async_request_refresh())
        else:
            data[key] = {**data[key], "latest": res}
            self.async_set_updated_data(data)
        if not (res.get("outputs") or {}).get("event", True):
            return
        self.hass.bus.async_fire(EVENT_DETECTION, {
            "key": key,
            "camera": res.get("meta", {}).get("camera"),
            "source": res.get("meta", {}).get("source"),
            "objects": res.get("objects"),
            "labels": res.get("labels"),
            "form": res.get("form_values"),
            "description": (res.get("lines") or [""])[0],
            "latency_ms": res.get("latency_ms"),
        })


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coord = CactusCoordinator(hass, entry.data[CONF_URL])
    await coord.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coord
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coord.start_ws()
    _register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coord: CactusCoordinator = hass.data[DOMAIN][entry.entry_id]
    await coord.stop_ws()
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return ok


def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, "analyze_now"):
        return

    def _coord() -> CactusCoordinator:
        return next(iter(hass.data[DOMAIN].values()))

    async def analyze_now(call: ServiceCall) -> None:
        await _coord().request("POST", f"/api/cameras/{int(call.data['camera_id'])}/analyze")

    async def add_camera(call: ServiceCall) -> None:
        body = {"name": call.data["name"], "url": call.data["url"],
                "interval_s": call.data.get("interval_s", 5), "labels": call.data.get("labels", ""),
                "language": call.data.get("language", "es"), "form": "", "enabled": True}
        await _coord().request("POST", "/api/cameras", json=body)
        await _coord().async_request_refresh()

    async def remove_camera(call: ServiceCall) -> None:
        await _coord().request("DELETE", f"/api/cameras/{int(call.data['camera_id'])}")
        await _coord().async_request_refresh()

    hass.services.async_register(DOMAIN, "analyze_now", analyze_now,
                                 vol.Schema({vol.Required("camera_id"): vol.Coerce(int)}))
    hass.services.async_register(DOMAIN, "add_camera", add_camera, vol.Schema({
        vol.Required("name"): cv.string, vol.Required("url"): cv.string,
        vol.Optional("interval_s", default=5): vol.Coerce(float),
        vol.Optional("labels", default=""): cv.string, vol.Optional("language", default="es"): cv.string}))
    hass.services.async_register(DOMAIN, "remove_camera", remove_camera,
                                 vol.Schema({vol.Required("camera_id"): vol.Coerce(int)}))
