"""Cactus Vision: API + web de gestión + orquestación de workers."""
import asyncio
import json
import logging
import os
import threading
import time
from pathlib import Path

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field, field_validator

from . import db
from .frigate_worker import FrigateWatcher, frigate_key
from .inference import Engine, label_present, parse_form, public_entry, summarize_objects
from .mqtt_pub import MqttBridge
from .rtsp_worker import RtspWorker, camera_key, mask_url, probe

logging.basicConfig(level=os.environ.get("CV_LOG_LEVEL", "INFO").upper(),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("cactus_vision")

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="Cactus Vision")
engine = Engine()
workers = {}  # cam_id -> RtspWorker
mqtt = None
frigate = None
sockets = set()
loop = None


# ---------------- modelos ----------------
class CameraIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=5)
    interval_s: float = Field(default=5, ge=0.2, le=3600)
    enabled: bool = True
    language: str = "es"
    labels: str = ""
    form: str = ""

    @field_validator("form")
    @classmethod
    def _form_json(cls, v):
        if v.strip():
            try:
                if not isinstance(json.loads(v), dict):
                    raise ValueError
            except ValueError:
                raise ValueError("El formulario debe ser un objeto JSON")
        return v


class FrigateIn(BaseModel):
    enabled: bool = False
    url: str = "http://ccab4aaf-frigate:5000"
    topic_prefix: str = "frigate"
    cameras: str = ""
    labels: str = ""
    language: str = "es"
    form: str = ""
    watch_labels: str = "person,car"


# ---------------- helpers ----------------
def _csv(text):
    return [x.strip() for x in (text or "").split(",") if x.strip()]


def announce_camera(cam):
    if mqtt:
        form = parse_form(cam["form"]) or {}
        mqtt.announce(camera_key(cam["id"]), cam["name"], _csv(cam["labels"]), list(form), True)


def announce_frigate(camera):
    if mqtt:
        cfg = db.get_frigate()
        form = parse_form(cfg["form"]) or {}
        mqtt.announce(frigate_key(camera), f"Frigate {camera}", _csv(cfg["watch_labels"]), list(form), False)


def start_worker(cam):
    stop_worker(cam["id"])
    if cam["enabled"]:
        w = RtspWorker(cam, engine)
        workers[cam["id"]] = w
        w.start()


def stop_worker(cam_id):
    w = workers.pop(cam_id, None)
    if w:
        w.stop()


def camera_status(cam):
    w = workers.get(cam["id"])
    st = w.status() if w else {"online": False, "error": "Deshabilitada", "paused": False,
                                "last_frame_ts": 0, "last_submit_ts": 0}
    latest = engine.latest.get(camera_key(cam["id"]))
    st["last_inference_ts"] = latest["ts"] if latest else 0
    st["latency_ms"] = latest["latency_ms"] if latest else None
    st["summary"] = (latest["lines"][0] if latest and latest["lines"] else "")
    return st


def cam_public(cam):
    d = dict(cam)
    d["url_masked"] = mask_url(cam["url"])
    d["key"] = camera_key(cam["id"])
    d["status"] = camera_status(cam)
    return d


def on_result(key, entry):
    """Se llama desde el hilo de inferencia con cada resultado."""
    result = entry["result"]
    labels = {l.lower(): label_present(result, l) for l in _csv(entry["labels"])}
    form = {k: (v.get("value") if isinstance(v, dict) else v) for k, v in (result.get("form") or {}).items()}
    lines = entry["lines"]
    if mqtt:
        payload = {
            "summary": lines[0] if lines else "",
            "count": len(result.get("objects") or []),
            "labels": labels,
            "form": form,
            "latency_ms": entry["latency_ms"],
            "ts": entry["ts"],
        }
        attrs = {
            "lines": lines,
            "scene": result.get("scene"),
            "objects": [{k: o.get(k) for k in ("id", "name", "score", "bbox", "position", "description")}
                        for o in result.get("objects") or []],
            "text": result.get("text"),
            "relations": result.get("relations"),
            "objects_count": summarize_objects(result),
            **entry["meta"],
        }
        mqtt.publish_result(key, payload, attrs)
    msg = public_entry(entry, with_image=True)
    msg["labels"] = labels
    msg["form_values"] = form
    if loop and sockets:
        asyncio.run_coroutine_threadsafe(_broadcast(json.dumps({"type": "result", "data": msg}, default=str)), loop)


async def _broadcast(text):
    for ws in list(sockets):
        try:
            await ws.send_text(text)
        except Exception:
            sockets.discard(ws)


def _online_loop():
    """Publica el estado online/offline de cada cámara cuando cambia."""
    last = {}
    while True:
        for cam in db.list_cameras():
            w = workers.get(cam["id"])
            online = bool(w and w.online)
            k = camera_key(cam["id"])
            if last.get(k) != online and mqtt:
                mqtt.publish_online(k, online)
                last[k] = online
        time.sleep(2)


# ---------------- ciclo de vida ----------------
@app.on_event("startup")
async def startup():
    global mqtt, frigate, loop
    loop = asyncio.get_running_loop()
    db.init()
    engine.listeners.append(on_result)
    engine.start()
    host = os.environ.get("MQTT_HOST")
    if host:
        mqtt = MqttBridge(host, os.environ.get("MQTT_PORT", 1883), os.environ.get("MQTT_USER"),
                          os.environ.get("MQTT_PASSWORD"))
        mqtt.start()
    else:
        log.warning("MQTT no configurado: los resultados solo se verán en la web y la integración")
    frigate = FrigateWatcher(engine, db.get_frigate, announce_frigate)
    if mqtt:
        mqtt.subscribe(frigate.topic(), lambda p: threading.Thread(target=frigate.handle, args=(p,), daemon=True).start())
    for cam in db.list_cameras():
        announce_camera(cam)
        start_worker(cam)
    threading.Thread(target=_online_loop, daemon=True).start()
    # precarga del modelo en segundo plano
    threading.Thread(target=engine.preload, daemon=True).start()
    threading.Thread(target=_supervisor_discovery, daemon=True).start()


def _supervisor_discovery():
    """Anuncia el add-on a Home Assistant para que la integración se configure sola."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return
    import socket

    import requests

    try:
        r = requests.post("http://supervisor/discovery", timeout=10,
                          headers={"Authorization": f"Bearer {token}"},
                          json={"service": "cactus_vision", "config": {"host": socket.gethostname(), "port": 8099}})
        log.info("Discovery enviado al Supervisor: %s", r.status_code)
    except Exception as e:
        log.warning("No se pudo enviar discovery: %s", e)


# ---------------- API cámaras ----------------
@app.get("/api/cameras")
def api_cameras():
    return [cam_public(c) for c in db.list_cameras()]


@app.post("/api/cameras")
def api_add(cam: CameraIn):
    c = db.add_camera(cam.model_dump())
    announce_camera(c)
    start_worker(c)
    return cam_public(c)


@app.put("/api/cameras/{cid}")
def api_update(cid: int, cam: CameraIn):
    if not db.get_camera(cid):
        raise HTTPException(404, "Cámara inexistente")
    c = db.update_camera(cid, cam.model_dump())
    announce_camera(c)
    start_worker(c)
    return cam_public(c)


@app.delete("/api/cameras/{cid}")
def api_delete(cid: int):
    if not db.get_camera(cid):
        raise HTTPException(404, "Cámara inexistente")
    stop_worker(cid)
    db.delete_camera(cid)
    engine.latest.pop(camera_key(cid), None)
    if mqtt:
        mqtt.remove(camera_key(cid))
    return {"ok": True}


@app.post("/api/cameras/{cid}/pause")
def api_pause(cid: int, paused: bool = True):
    w = workers.get(cid)
    if not w:
        raise HTTPException(409, "La cámara no está activa")
    w.paused = paused
    return {"paused": w.paused}


@app.post("/api/cameras/{cid}/analyze")
def api_analyze_now(cid: int):
    """Fuerza una inferencia con el último frame recibido."""
    w = workers.get(cid)
    if not w or w.last_frame is None:
        raise HTTPException(409, "Sin frames de esta cámara")
    engine.submit(w.key, w.last_frame, w.cam, {"source": "rtsp", "camera": w.cam["name"], "manual": True})
    return {"queued": True}


@app.post("/api/test")
def api_test(body: dict):
    ok, res = probe(body.get("url", ""))
    if not ok:
        return {"ok": False, "error": res}
    h, w = res.shape[:2]
    return {"ok": True, "width": w, "height": h}


# ---------------- resultados ----------------
def _latest_or_404(key):
    e = engine.latest.get(key)
    if not e:
        raise HTTPException(404, "Todavía no hay resultados")
    return e


@app.get("/api/state")
def api_state():
    """Estado completo para la integración de HA."""
    sources = []
    for cam in db.list_cameras():
        k = camera_key(cam["id"])
        sources.append({"key": k, "name": cam["name"], "kind": "rtsp", "labels": _csv(cam["labels"]),
                        "form": list((parse_form(cam["form"]) or {}).keys()),
                        "online": camera_status(cam)["online"], "latest": public_entry(engine.latest.get(k))})
    cfg = db.get_frigate()
    for camname in sorted(frigate.cameras if frigate else []):
        k = frigate_key(camname)
        sources.append({"key": k, "name": f"Frigate {camname}", "kind": "frigate",
                        "labels": _csv(cfg["watch_labels"]), "form": list((parse_form(cfg["form"]) or {}).keys()),
                        "online": None, "latest": public_entry(engine.latest.get(k))})
    return {"sources": sources, "stats": api_stats()}


@app.get("/api/results/{key}")
def api_result(key: str):
    return public_entry(_latest_or_404(key), with_image=True)


@app.get("/api/results/{key}/frame.jpg")
def api_frame(key: str):
    return Response(_latest_or_404(key)["jpeg"], media_type="image/jpeg")


@app.get("/api/results/{key}/annotated.jpg")
def api_annotated(key: str):
    return Response(_latest_or_404(key)["annotated"], media_type="image/jpeg")


@app.post("/api/analyze")
async def api_analyze_upload(request: Request, language: str = "es"):
    """Analiza una imagen subida (cuerpo = bytes de la imagen). No publica a HA."""
    data = await request.body()
    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise HTTPException(400, "Imagen inválida")
    result, ms = await asyncio.to_thread(engine.infer, frame, language)
    from .inference import description_lines, encode_jpeg
    entry = {"key": "upload", "ts": time.time(), "latency_ms": round(ms, 1), "result": result,
             "lines": description_lines(result), "jpeg": encode_jpeg(frame), "meta": {"source": "upload"}}
    return public_entry(entry, with_image=True)


# ---------------- Frigate ----------------
@app.get("/api/frigate")
def api_frigate_get():
    cfg = db.get_frigate()
    cfg["status"] = {"events": frigate.events if frigate else 0, "last_event": frigate.last_event if frigate else None,
                     "cameras": sorted(frigate.cameras) if frigate else [], "mqtt": bool(mqtt and mqtt.connected)}
    return cfg


@app.put("/api/frigate")
def api_frigate_put(cfg: FrigateIn):
    saved = db.set_frigate(cfg.model_dump())
    if mqtt and frigate:
        mqtt.subscribe(frigate.topic(), lambda p: threading.Thread(target=frigate.handle, args=(p,), daemon=True).start())
        for camname in frigate.cameras:
            announce_frigate(camname)
    return saved


@app.post("/api/frigate/test")
def api_frigate_test(body: dict):
    ok, res = frigate.test(body.get("url", ""))
    return {"ok": ok, "cameras": res} if ok else {"ok": False, "error": res}


@app.get("/api/stats")
def api_stats():
    return {**engine.stats, "queue": engine.queue_size(), "mqtt": bool(mqtt and mqtt.connected),
            "mqtt_configured": mqtt is not None}


# ---------------- WebSocket ----------------
@app.websocket("/ws/events")
async def ws_events(ws: WebSocket):
    await ws.accept()
    sockets.add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        sockets.discard(ws)


# ---------------- web ----------------
@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.exception_handler(ValueError)
async def value_error(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=400)
