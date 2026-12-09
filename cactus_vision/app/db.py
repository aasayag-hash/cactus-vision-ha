"""Persistencia SQLite de cámaras y ajustes."""
import json
import os
import sqlite3
import threading

DB_PATH = os.environ.get("CV_DB", "/data/cactus_vision.db")
_lock = threading.Lock()

CAMERA_FIELDS = ("name", "url", "interval_s", "enabled", "language", "labels", "form")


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


def _row(r):
    d = dict(r)
    d["enabled"] = bool(d["enabled"])
    return d


def list_cameras():
    with _lock, _conn() as c:
        return [_row(r) for r in c.execute("SELECT * FROM cameras ORDER BY id")]


def get_camera(cid):
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM cameras WHERE id=?", (cid,)).fetchone()
        return _row(r) if r else None


def add_camera(data):
    vals = [data[f] for f in CAMERA_FIELDS]
    with _lock, _conn() as c:
        cur = c.execute(
            f"INSERT INTO cameras({','.join(CAMERA_FIELDS)}) VALUES({','.join('?' * len(vals))})", vals
        )
        cid = cur.lastrowid
    return get_camera(cid)


def update_camera(cid, data):
    sets = ",".join(f"{f}=?" for f in CAMERA_FIELDS)
    with _lock, _conn() as c:
        c.execute(f"UPDATE cameras SET {sets} WHERE id=?", [data[f] for f in CAMERA_FIELDS] + [cid])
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
}


def get_frigate():
    with _lock, _conn() as c:
        r = c.execute("SELECT v FROM settings WHERE k='frigate'").fetchone()
    cfg = dict(FRIGATE_DEFAULTS)
    if r:
        cfg.update(json.loads(r["v"]))
    return cfg


def set_frigate(cfg):
    merged = dict(FRIGATE_DEFAULTS)
    merged.update({k: v for k, v in cfg.items() if k in FRIGATE_DEFAULTS})
    with _lock, _conn() as c:
        c.execute("INSERT OR REPLACE INTO settings(k,v) VALUES('frigate',?)", (json.dumps(merged),))
    return merged
