"""Sensores: descripción, cantidad de objetos, latencia y campos del formulario."""
from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfTime

from .const import DOMAIN
from .entity import CactusEntity, output_on, setup_dynamic


async def async_setup_entry(hass, entry, async_add_entities):
    coord = hass.data[DOMAIN][entry.entry_id]

    def build(key, src):
        ents = []
        if output_on(src, "sensors.description"):
            ents.append(DescriptionSensor(coord, key))
        if output_on(src, "sensors.objects"):
            ents.append(ObjectsSensor(coord, key))
        if output_on(src, "sensors.latency"):
            ents.append(LatencySensor(coord, key))
        if output_on(src, "sensors.form"):
            ents += [FormSensor(coord, key, f) for f in src.get("form", [])]
        return ents

    setup_dynamic(coord, async_add_entities, build)


class DescriptionSensor(CactusEntity, SensorEntity):
    _attr_icon = "mdi:eye"
    output_toggle = "sensors.description"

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
        attrs = {"objects_count": lt.get("objects"),
                 "analyzed_at": datetime.fromtimestamp(lt["ts"], timezone.utc).isoformat(),
                 **(lt.get("meta") or {})}
        src = self.source
        if output_on(src, "attributes.lines"):
            attrs["lines"] = lt.get("lines")
        if output_on(src, "attributes.scene"):
            attrs["scene"] = res.get("scene")
        if output_on(src, "attributes.objects"):
            attrs["objects"] = [{k: o.get(k) for k in ("id", "name", "score", "bbox", "position", "description")}
                                for o in res.get("objects") or []]
        if output_on(src, "attributes.text"):
            attrs["text"] = res.get("text")
        if output_on(src, "attributes.relations"):
            attrs["relations"] = res.get("relations")
        if output_on(src, "attributes.reasoning"):
            attrs["reasoning"] = res.get("reasoning")
        if output_on(src, "attributes.raw"):
            attrs["raw"] = {**res, "objects": [{k: v for k, v in o.items() if k != "mask"}
                                                for o in res.get("objects") or []]}
        return attrs


class ObjectsSensor(CactusEntity, SensorEntity):
    _attr_icon = "mdi:shape"
    output_toggle = "sensors.objects"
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
    output_toggle = "sensors.latency"

    def __init__(self, coord, key):
        super().__init__(coord, key, "latency", "Latencia")

    @property
    def native_value(self):
        return (self.latest or {}).get("latency_ms")


class FormSensor(CactusEntity, SensorEntity):
    _attr_icon = "mdi:form-select"
    output_toggle = "sensors.form"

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
