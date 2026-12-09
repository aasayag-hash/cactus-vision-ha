"""Entidad image: último frame analizado con cajas y etiquetas dibujadas."""
from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.image import ImageEntity

from .const import DOMAIN
from .entity import CactusEntity, output_on, setup_dynamic


async def async_setup_entry(hass, entry, async_add_entities):
    coord = hass.data[DOMAIN][entry.entry_id]
    setup_dynamic(coord, async_add_entities,
                  lambda key, src: [AnnotatedImage(hass, coord, key)] if output_on(src, "image") else [])


class AnnotatedImage(CactusEntity, ImageEntity):
    _attr_content_type = "image/jpeg"
    output_toggle = "image"

    def __init__(self, hass, coord, key):
        CactusEntity.__init__(self, coord, key, "annotated", "Último análisis")
        ImageEntity.__init__(self, hass)

    @property
    def image_last_updated(self):
        lt = self.latest
        return datetime.fromtimestamp(lt["ts"], timezone.utc) if lt else None

    async def async_image(self):
        if not self.latest:
            return None
        return await self.coordinator.fetch_image(self.key)
