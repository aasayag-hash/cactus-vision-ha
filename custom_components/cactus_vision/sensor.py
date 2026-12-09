"""Sensores: descripción, cantidad de objetos, latencia y campos del formulario."""
from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfTime

from .const import DOMAIN
from .entity import CactusEntity, setup_dynamic


async def async_setup_entry(hass, entry, async_add_entities):
    coord = hass.data[DOMAIN][entry.entry_id]

    def build(key, src):
        ents = [DescriptionSensor(coord, key), ObjectsSensor(coord, key), LatencySensor(coord, key)]
        ents += [FormSensor(coord, key, f) for f in src.get("form", [])]
        return ents

    setup_dynamic(coord, async_add_entities, build)


class DescriptionSensor(CactusEntity, SensorEntity):
    _attr_icon = "mdi:eye"

    def __init__(self, coord, key):
        super().__init__(coord, key, "description", "Descripción")

    @property
    def native_value(self):
        lines = (self.latest or {}).get("lines") or []
        return lines[0][:255] if lines else None

    @property
    def extra_state_attributes(self):
        lt = self.latest
        if not lt:
            return None
        res = lt.get("result") or {}
        return {
            "lines": lt.get("lines"),
            "scene": res.get("scene"),
            "objects": lt.get("objects"),
            "text": res.get("text"),
            "reasoning": res.get("reasoning"),
            "analyzed_at": datetime.fromtimestamp(lt["ts"], timezone.utc).isoformat(),
            **(lt.get("meta") or {}),
        }


class ObjectsSensor(CactusEntity, SensorEntity):
    _attr_icon = "mdi:shape"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coord, key):
        super().__init__(coord, key, "objects", "Objetos")

    @property
    def native_value(self):
        lt = self.latest
        return sum((lt.get("objects") or {}).values()) if lt else None

    @property
    def extra_state_attributes(self):
        return (self.latest or {}).get("objects")


class LatencySensor(CactusEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS

    def __init__(self, coord, key):
        super().__init__(coord, key, "latency", "Latencia")

    @property
    def native_value(self):
        return (self.latest or {}).get("latency_ms")


class FormSensor(CactusEntity, SensorEntity):
    _attr_icon = "mdi:form-select"

    def __init__(self, coord, key, field):
        super().__init__(coord, key, f"f_{field}", field)
        self.field = field

    @property
    def native_value(self):
        f = ((self.latest or {}).get("result") or {}).get("form") or {}
        v = f.get(self.field)
        return v.get("value") if isinstance(v, dict) else v

    @property
    def extra_state_attributes(self):
        f = ((self.latest or {}).get("result") or {}).get("form") or {}
        v = f.get(self.field)
        return {"probabilities": v.get("probabilities")} if isinstance(v, dict) else None
