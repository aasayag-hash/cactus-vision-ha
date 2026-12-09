"""Modo Frigate: cuando Frigate publica un evento nuevo, se baja el snapshot y se infiere una sola vez."""
import json
import logging
import time

import cv2
import numpy as np
import requests

log = logging.getLogger("cactus_vision.frigate")


def frigate_key(camera):
    return f"frigate_{camera}"


def _csv(text):
    return [x.strip() for x in (text or "").split(",") if x.strip()]


class FrigateWatcher:
    def __init__(self, engine, get_cfg, on_new_camera):
        self.engine = engine
        self.get_cfg = get_cfg
        self.on_new_camera = on_new_camera
        self.seen = {}  # event_id -> ts (debounce)
        self.cameras = set()
        self.last_event = None
        self.events = 0

    def topic(self):
        return f"{self.get_cfg()['topic_prefix']}/events"

    def handle(self, payload):
        cfg = self.get_cfg()
        if not cfg["enabled"]:
            return
        msg = json.loads(payload)
        if msg.get("type") != "new":
            return
        ev = msg.get("after") or {}
        ev_id, camera, label = ev.get("id"), ev.get("camera"), ev.get("label")
        if not ev_id or not camera:
            return
        cams, labels = _csv(cfg["cameras"]), _csv(cfg["labels"])
        if cams and camera not in cams:
            return
        if labels and label not in labels:
            return
        now = time.time()
        self.seen = {k: t for k, t in self.seen.items() if now - t < 600}
        if ev_id in self.seen:
            return
        self.seen[ev_id] = now
        frame = self.fetch_snapshot(cfg["url"], ev_id)
        if frame is None:
            return
        self.events += 1
        self.last_event = {"id": ev_id, "camera": camera, "label": label, "ts": now}
        if camera not in self.cameras:
            self.cameras.add(camera)
            self.on_new_camera(camera)
        opts = {"language": cfg["language"], "form": cfg["form"], "labels": cfg["watch_labels"],
                "outputs": cfg["outputs"]}
        self.engine.submit(frigate_key(camera), frame, opts,
                           {"source": "frigate", "camera": camera, "event_id": ev_id, "frigate_label": label})

    def fetch_snapshot(self, base_url, ev_id):
        url = f"{base_url.rstrip('/')}/api/events/{ev_id}/snapshot.jpg"
        for attempt in range(3):  # el snapshot puede tardar un instante en existir
            try:
                r = requests.get(url, params={"bbox": 0}, timeout=5)
                if r.ok and r.content:
                    frame = cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)
                    if frame is not None:
                        return frame
            except requests.RequestException as e:
                log.warning("Snapshot de Frigate falló (%s): %s", url, e)
            time.sleep(0.7 * (attempt + 1))
        log.warning("No se pudo obtener el snapshot del evento %s", ev_id)
        return None

    def test(self, base_url):
        try:
            r = requests.get(f"{base_url.rstrip('/')}/api/config", timeout=5)
            r.raise_for_status()
            return True, sorted((r.json().get("cameras") or {}).keys())
        except Exception as e:
            return False, str(e)
