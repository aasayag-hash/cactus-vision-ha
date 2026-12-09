"""Base de entidades y alta dinámica de fuentes nuevas."""
from __future__ import annotations

from collections.abc import Callable

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


def outputs_of(src: dict | None) -> dict:
    return (src or {}).get("outputs") or {}


def output_on(src: dict | None, path: str) -> bool:
    """Lee un toggle de 'Salidas' (p.ej. 'sensors.objects' o 'image'); por defecto activo."""
    node = outputs_of(src)
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return True
        node = node[part]
    return bool(node)


class CactusEntity(CoordinatorEntity):
    _attr_has_entity_name = True
    output_toggle: str | None = None  # salida que habilita esta entidad

    def __init__(self, coordinator, key: str, suffix: str, name: str) -> None:
        super().__init__(coordinator)
        self.key = key
        src = coordinator.data[key]
        self._attr_unique_id = f"{DOMAIN}_{key}_{suffix}"
        self._attr_name = name
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, key)}, name=f"Cactus Vision {src['name']}",
            manufacturer="Cactus Vision", model="Mirage",
        )

    @property
    def source(self) -> dict | None:
        return (self.coordinator.data or {}).get(self.key)

    @property
    def latest(self) -> dict | None:
        src = self.source
        return src.get("latest") if src else None

    @property
    def available(self) -> bool:
        if not (super().available and self.source is not None):
            return False
        return self.output_toggle is None or output_on(self.source, self.output_toggle)


def setup_dynamic(coordinator, async_add_entities, build: Callable[[str, dict], list]) -> None:
    """Crea entidades para cada fuente y para las que aparezcan después."""
    known: set[str] = set()

    def _sync() -> None:
        new = []
        for key, src in (coordinator.data or {}).items():
            if key not in known:
                known.add(key)
                new.extend(build(key, src))
        if new:
            async_add_entities(new)

    _sync()
    coordinator.async_add_listener(_sync)


def label_present(latest: dict | None, label: str) -> bool:
    if not latest:
        return False
    label = label.strip().lower()
    return any(label in str(o.get("name", "")).lower() for o in (latest.get("result") or {}).get("objects") or [])
