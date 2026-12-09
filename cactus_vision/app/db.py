"""Persistencia SQLite de cámaras y ajustes."""
import json
import os
import sqlite3
import threading

DB_PATH = os.environ.get("CV_DB", "/data/cactus_vision.db")
_lock = threading.Lock()

CAMERA_FIELDS = ("name", "url", "interval_s", "enabled", "language", "labels", "form", "outputs")

# Qué publica cada cámara. Se guarda como JSON y se completa siempre con estos defaults.
DEFAULT_OUTPUTS = {
    "mqtt": True,            # publicar por MQTT Discovery
    "event": True,           # disparar cactus_vision_detection (integración)
    "image": True,           # entidad image con la imagen anotada (integración)
    "min_score": 0.0,        # descartar objetos con score menor (0-1)
    "sensors": {             # entidades a crear
        "description": True,
        "objects": True,
        "labels": True,
        "form": True,
        "online": True,
        "latency": True,
    },
    "attributes": {          # atributos del sensor de descripción
        "lines": True,
        "scene": True,
        "objects": True,
        "text": True,
        "relations": False,
        "reasoning": False,
        "raw": False,        # JSON completo del modelo (sin máscaras)
    },
}


def merge_outputs(value):
    """Combina lo guardado (dict o JSON) con los defaults."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else {}
        except ValueError:
            value = {}
    value = value or {}
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULT_OUTPUTS.items()}
    for k, v in value.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k].update({kk: bool(vv) for kk, vv in v.items() if kk in out[k]})
        elif k in out:
            out[k] = v
    out["min_score"] = max(0.0, min(1.0, float(out.get("min_score") or 0)))
    return out


def _conn():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _lock, _conn() as c:
        c.execute(
            """CREATE TABLE IF NOT EXISTS cameras(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                interval_s REAL NOT NULL DEFAULT 5,
                enabled INTEGER NOT NULL DEFAULT 1,
                language TEXT NOT NULL DEFAULT 'es',
                labels TEXT NOT NULL DEFAULT '',
                form TEXT NOT NULL DEFAULT ''
            )"""
        )
        c.execute("CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT)")
        cols = {r[1] for r in c.execute("PRAGMA table_info(cameras)")}
        if "outputs" not in cols:  # migración desde 0.1.0
            c.execute("ALTER TABLE cameras ADD COLUMN outputs TEXT NOT NULL DEFAULT ''")


def _row(r):
    d = dict(r)
    d["enabled"] = bool(d["enabled"])
    d["outputs"] = merge_outputs(d.get("outputs"))
    return d


def _vals(data):
    return [json.dumps(merge_outputs(data[f])) if f == "outputs" else data[f] for f in CAMERA_FIELDS]


def list_cameras():
    with _lock, _conn() as c:
        return [_row(r) for r in c.execute("SELECT * FROM cameras ORDER BY id")]


def get_camera(cid):
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM cameras WHERE id=?", (cid,)).fetchone()
        return _row(r) if r else None


def add_camera(data):
    vals = _vals(data)
    with _lock, _conn() as c:
        cur = c.execute(
            f"INSERT INTO cameras({','.join(CAMERA_FIELDS)}) VALUES({','.join('?' * len(vals))})", vals
        )
        cid = cur.lastrowid
    return get_camera(cid)


def update_camera(cid, data):
    sets = ",".join(f"{f}=?" for f in CAMERA_FIELDS)
    with _lock, _conn() as c:
        c.execute(f"UPDATE cameras SET {sets} WHERE id=?", _vals(data) + [cid])
    return get_camera(cid)


def delete_camera(cid):
    with _lock, _conn() as c:
        c.execute("DELETE FROM cameras WHERE id=?", (cid,))


FRIGATE_DEFAULTS = {
    "enabled": False,
    "url": "http://ccab4aaf-frigate:5000",
    "topic_prefix": "frigate",
    "cameras": "",
    "labels": "",
    "language": "es",
    "form": "",
    "watch_labels": "person,car",
    "outputs": {},
}


def get_frigate():
    with _lock, _conn() as c:
        r = c.execute("SELECT v FROM settings WHERE k='frigate'").fetchone()
    cfg = dict(FRIGATE_DEFAULTS)
    if r:
        cfg.update(json.loads(r["v"]))
    cfg["outputs"] = merge_outputs(cfg.get("outputs"))
    return cfg


def set_frigate(cfg):
    merged = dict(FRIGATE_DEFAULTS)
    merged.update({k: v for k, v in cfg.items() if k in FRIGATE_DEFAULTS})
    with _lock, _conn() as c:
        c.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('frigate',?)", (json.dumps(merged),))
    return merged


def get_frigate_cameras():
    """Cámaras de Frigate vistas alguna vez (para re-anunciarlas tras reiniciar)."""
    with _lock, _conn() as c:
        r = c.execute("SELECT v FROM settings WHERE k='frigate_cameras'").fetchone()
    return json.loads(r["v"]) if r else []


def set_frigate_cameras(names):
    with _lock, _conn() as c:
        c.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('frigate_cameras',?)", (json.dumps(list(names)),))


# ---------- MQTT ----------
MQTT_DEFAULTS = {
    "enabled": True,
    "mode": "auto",            # auto = broker que informa Home Assistant (Supervisor); manual = el de abajo
    "host": "",
    "port": 1883,
    "username": "",
    "password": "",
    "tls": False,
    "base_topic": "cactus_vision",
    "discovery_prefix": "homeassistant",
}


def get_mqtt():
    with _lock, _conn() as c:
        r = c.execute("SELECT v FROM settings WHERE k='mqtt'").fetchone()
    cfg = dict(MQTT_DEFAULTS)
    if r:
        cfg.update(json.loads(r["v"]))
    return cfg


def set_mqtt(cfg):
    merged = get_mqtt()
    for k, v in cfg.items():
        if k not in MQTT_DEFAULTS:
            continue
        if k == "password" and not v:  # vacío = conservar la contraseña guardada
            continue
        merged[k] = v
    if cfg.get("clear_password"):
        merged["password"] = ""
    with _lock, _conn() as c:
        c.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('mqtt',?)", (json.dumps(merged),))
    return merged
