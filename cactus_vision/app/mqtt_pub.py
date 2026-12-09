"""Publicación MQTT con Home Assistant Discovery + suscripción a eventos de Frigate."""
import json
import logging
import re
import threading

import paho.mqtt.client as mqtt

log = logging.getLogger("cactus_vision.mqtt")

BASE = "cactus_vision"
DISCOVERY = "homeassistant"
AVAIL = f"{BASE}/status"


def slug(text):
    return re.sub(r"[^a-z0-9_]+", "_", str(text).lower()).strip("_") or "x"


class MqttBridge:
    def __init__(self, host, port, user, password):
        self.host, self.port = host, int(port)
        self.connected = False
        self._published = {}  # key -> [topics de config]
        self._subs = {}  # topic -> callback(payload_bytes)
        self._lock = threading.Lock()
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="cactus_vision")
        if user:
            self.client.username_pw_set(user, password or None)
        self.client.will_set(AVAIL, "offline", retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

    def start(self):
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, rc, props=None):
        self.connected = not rc.is_failure if hasattr(rc, "is_failure") else rc == 0
        log.info("MQTT conectado a %s:%s (%s)", self.host, self.port, rc)
        client.publish(AVAIL, "online", retain=True)
        for topic in list(self._subs):
            client.subscribe(topic)

    def _on_disconnect(self, client, userdata, flags, rc, props=None):
        self.connected = False
        log.warning("MQTT desconectado (%s)", rc)

    def _on_message(self, client, userdata, msg):
        cb = self._subs.get(msg.topic)
        if cb:
            try:
                cb(msg.payload)
            except Exception:
                log.exception("Error procesando %s", msg.topic)

    def subscribe(self, topic, callback):
        old = [t for t in self._subs if t != topic and self._subs[t] is callback]
        for t in old:
            self._subs.pop(t, None)
            self.client.unsubscribe(t)
        self._subs[topic] = callback
        if self.connected:
            self.client.subscribe(topic)

    # ---------- discovery ----------
    def announce(self, key, name, labels, form_fields, with_online):
        """Publica (o re-publica) las entidades de una fuente."""
        dev = {"identifiers": [f"{BASE}_{key}"], "name": f"Cactus Vision {name}",
               "manufacturer": "Cactus Vision", "model": "Mirage"}
        state = f"{BASE}/{key}/state"
        attrs = f"{BASE}/{key}/attributes"
        common = {"availability_topic": AVAIL, "device": dev}
        configs = {
            f"{DISCOVERY}/sensor/{BASE}_{key}/description/config": {
                **common, "name": "Descripción", "unique_id": f"{BASE}_{key}_description",
                "state_topic": state, "value_template": "{{ value_json.summary[:250] }}",
                "json_attributes_topic": attrs, "icon": "mdi:eye",
            },
            f"{DISCOVERY}/sensor/{BASE}_{key}/objects/config": {
                **common, "name": "Objetos", "unique_id": f"{BASE}_{key}_objects",
                "state_topic": state, "value_template": "{{ value_json.count }}",
                "state_class": "measurement", "icon": "mdi:shape",
            },
            f"{DISCOVERY}/sensor/{BASE}_{key}/latency/config": {
                **common, "name": "Latencia", "unique_id": f"{BASE}_{key}_latency",
                "state_topic": state, "value_template": "{{ value_json.latency_ms }}",
                "unit_of_measurement": "ms", "entity_category": "diagnostic",
            },
        }
        if with_online:
            configs[f"{DISCOVERY}/binary_sensor/{BASE}_{key}/online/config"] = {
                **common, "name": "Stream", "unique_id": f"{BASE}_{key}_online",
                "state_topic": f"{BASE}/{key}/online", "device_class": "connectivity",
            }
        for label in labels:
            s = slug(label)
            configs[f"{DISCOVERY}/binary_sensor/{BASE}_{key}/l_{s}/config"] = {
                **common, "name": label.strip().capitalize(), "unique_id": f"{BASE}_{key}_l_{s}",
                "state_topic": state, "device_class": "occupancy",
                "value_template": f"{{{{ 'ON' if value_json.labels['{label.strip().lower()}'] else 'OFF' }}}}",
            }
        for field in form_fields:
            s = slug(field)
            configs[f"{DISCOVERY}/sensor/{BASE}_{key}/f_{s}/config"] = {
                **common, "name": field, "unique_id": f"{BASE}_{key}_f_{s}",
                "state_topic": state, "value_template": f"{{{{ value_json.form['{field}'] }}}}",
            }
        with self._lock:
            for topic in set(self._published.get(key, [])) - set(configs):
                self.client.publish(topic, "", retain=True)
            for topic, payload in configs.items():
                self.client.publish(topic, json.dumps(payload), retain=True)
            self._published[key] = list(configs)

    def remove(self, key):
        with self._lock:
            for topic in self._published.pop(key, []):
                self.client.publish(topic, "", retain=True)
        for t in ("state", "attributes", "online"):
            self.client.publish(f"{BASE}/{key}/{t}", "", retain=True)

    def publish_online(self, key, online):
        self.client.publish(f"{BASE}/{key}/online", "ON" if online else "OFF", retain=True)

    def publish_result(self, key, payload, attributes):
        self.client.publish(f"{BASE}/{key}/state", json.dumps(payload, ensure_ascii=False), retain=True)
        self.client.publish(f"{BASE}/{key}/attributes", json.dumps(attributes, ensure_ascii=False), retain=True)
