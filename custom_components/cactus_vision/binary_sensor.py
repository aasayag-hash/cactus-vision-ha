"""Binary sensors: objeto vigilado presente y stream online."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory

from .const import DOMAIN
from .entity import CactusEntity, label_present, output_on, setup_dynamic


async def async_setup_entry(hass, entry, async_add_entities):
    coord = hass.data[DOMAIN][entry.entry_id]

    def build(key, src):
        ents = [LabelSensor(coord, key, l) for l in src.get("labels", [])] if output_on(src, "sensors.labels") else []
        if src.get("kind") == "rtsp" and output_on(src, "sensors.online"):
            ents.append(OnlineSensor(coord, key))
        return ents

    setup_dynamic(coord, async_add_entities, build)


class LabelSensor(CactusEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY
    output_toggle = "sensors.labels"

    def __init__(self, coord, key, label):
        super().__init__(coord, key, f"l_{label.lower()}", label.capitalize())
        self.label = label

    @property
    def is_on(self):
        return label_present(self.latest, self.label)


class OnlineSensor(CactusEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    output_toggle = "sensors.online"

    def __init__(self, coord, key):
        super().__init__(coord, key, "online", "Stream")

    @property
    def is_on(self):
        return bool((self.source or {}).get("online"))
