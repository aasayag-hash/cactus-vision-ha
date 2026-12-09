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
    outputs: dict = Field(default_factory=dict)

    @field_validator("outputs")
    @classmethod
    def _outputs(cls, v):
        return db.merge_outputs(v)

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
    outputs: dict = Field(default_factory=dict)


# ---------------- helpers ----------------
def _csv(text):
    return [x.strip() for x in (text or "").split(",") if x.strip()]


def _announce(key, name, labels, form_text, with_online, outputs):
    if not mqtt:
        return
    if not outputs["mqtt"]:
        mqtt.remove(key)  # salida MQTT desactivada: borrar entidades de HA
        return
    form = parse_form(form_text) or {}
    mqtt.announce(key, name, _csv(labels), list(form), with_online, outputs["sensors"])


def announce_camera(cam):
    _announce(camera_key(cam["id"]), cam["name"], cam["labels"], cam["form"], True, cam["outputs"])


def announce_frigate(camera):
    cfg = db.get_frigate()
    _announce(frigate_key(camera), f"Frigate {camera}", cfg["watch_labels"], cfg["form"], False, cfg["outputs"])


def _new_frigate_camera(camera):
    db.set_frigate_cameras(sorted(frigate.cameras))
    announce_frigate(camera)


def build_attributes(result, lines, meta, attrs_cfg):
    """Arma los atributos publicados según lo que el usuario eligió en 'Salidas'."""
    attrs = {"objects_count": summarize_objects(result), **meta}
    if attrs_cfg.get("lines"):
        attrs["lines"] = lines
    if attrs_cfg.get("scene"):
        attrs["scene"] = result.get("scene")
    if attrs_cfg.get("objects"):
        attrs["objects"] = [{k: o.get(k) for k in ("id", "name", "score", "bbox", "position", "description")}
                            for o in result.get("objects") or []]
    if attrs_cfg.get("text"):
        attrs["text"] = result.get("text")
    if attrs_cfg.get("relations"):
        attrs["relations"] = result.get("relations")
    if attrs_cfg.get("reasoning"):
        attrs["reasoning"] = result.get("reasoning")
    if attrs_cfg.get("raw"):
        attrs["raw"] = strip_masks(result)
    return attrs


def strip_masks(result):
    r = dict(result)
    r["objects"] = [{k: v for k, v in o.items() if k != "mask"} for o in result.get("objects") or []]
    return r


def _real_url(url, stored):
    """Si la URL llega enmascarada (user:***@), conservar la guardada."""
    return stored if stored and url == mask_url(stored) else url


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
    d["url"] = d["url_masked"] = mask_url(cam["url"])  # nunca exponer la contraseña
    d["key"] = camera_key(cam["id"])
    d["status"] = camera_status(cam)
    return d


def on_result(key, entry):
    """Se llama desde el hilo de inferencia con cada resultado."""
    result = entry["result"]
    labels = {l.lower(): label_present(result, l) for l in _csv(entry["labels"])}
    form = {k: (v.get("value") if isinstance(v, dict) else v) for k, v in (result.get("form") or {}).items()}
    lines = entry["lines"]
    outputs = db.merge_outputs(entry.get("outputs"))
    if mqtt and outputs["mqtt"]:
        payload = {
            "summary": lines[0] if lines else "",
            "count": len(result.get("objects") or []),
            "labels": labels,
            "form": form,
            "latency_ms": entry["latency_ms"],
            "ts": entry["ts"],
        }
        mqtt.publish_result(key, payload, build_attributes(result, lines, entry["meta"], outputs["attributes"]))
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
            o = cam["outputs"]
            if last.get(k) != online and mqtt and o["mqtt"] and o["sensors"]["online"]:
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
    frigate = FrigateWatcher(engine, db.get_frigate, _new_frigate_camera)
    frigate.cameras = set(db.get_frigate_cameras())
    start_mqtt()
    for cam in db.list_cameras():
        start_worker(cam)
    threading.Thread(target=_online_loop, daemon=True).start()
    # precarga del modelo en segundo plano
    threading.Thread(target=engine.preload, daemon=True).start()
    threading.Thread(target=_supervisor_discovery, daemon=True).start()


def effective_mqtt(cfg=None):
    """Conexión MQTT a usar: la manual guardada o la que informa el Supervisor (variables de entorno)."""
    cfg = cfg or db.get_mqtt()
    if cfg["mode"] == "manual":
        return {"host": cfg["host"], "port": int(cfg["port"] or 1883), "username": cfg["username"],
                "password": cfg["password"], "tls": bool(cfg["tls"]), "source": "manual"}
    return {"host": os.environ.get("MQTT_HOST", ""), "port": int(os.environ.get("MQTT_PORT") or 1883),
            "username": os.environ.get("MQTT_USER", ""), "password": os.environ.get("MQTT_PASSWORD", ""),
            "tls": False, "source": "auto"}


def _frigate_cb(payload):
    threading.Thread(target=frigate.handle, args=(payload,), daemon=True).start()


def _announce_all():
    for cam in db.list_cameras():
        announce_camera(cam)
        w = workers.get(cam["id"])
        o = cam["outputs"]
        if mqtt and o["mqtt"] and o["sensors"]["online"]:
            mqtt.publish_online(camera_key(cam["id"]), bool(w and w.online))
    for camname in (frigate.cameras if frigate else []):
        announce_frigate(camname)


def start_mqtt():
    """(Re)crea el cliente MQTT con la configuración actual."""
    global mqtt
    if mqtt:
        mqtt.stop()
        mqtt = None
    cfg = db.get_mqtt()
    conn = effective_mqtt(cfg)
    if not cfg["enabled"]:
        log.info("Salida MQTT desactivada desde la web")
        return
    if not conn["host"]:
        log.warning("MQTT sin broker: configuralo en la pestaña MQTT")
        return
    bridge = MqttBridge(conn["host"], conn["port"], conn["username"], conn["password"],
                        cfg["base_topic"], cfg["discovery_prefix"], conn["tls"])
    bridge.on_connected = _announce_all
    if frigate:
        bridge.subscribe(frigate.topic(), _frigate_cb)
    mqtt = bridge
    bridge.start()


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
    old = db.get_camera(cid)
    if not old:
        raise HTTPException(404, "Cámara inexistente")
    data = cam.model_dump()
    data["url"] = _real_url(data["url"], old["url"])
    c = db.update_camera(cid, data)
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


@app.get("/api/cameras/{cid}/preview.jpg")
def api_preview(cid: int):
    """Último frame recibido del stream (sin analizar), para la vista previa."""
    w = workers.get(cid)
    if not w or w.last_frame is None:
        raise HTTPException(404, "Sin frames de esta cámara")
    from .inference import encode_jpeg
    return Response(encode_jpeg(w.last_frame, 70), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/outputs/defaults")
def api_outputs_defaults():
    return db.DEFAULT_OUTPUTS


@app.post("/api/test")
def api_test(body: dict):
    url = body.get("url", "")
    if body.get("id"):
        old = db.get_camera(int(body["id"]))
        url = _real_url(url, old["url"] if old else "")
    ok, res = probe(url)
    if not ok:
        return {"ok": False, "error": res}
    import base64

    from .inference import encode_jpeg
    h, w = res.shape[:2]
    return {"ok": True, "width": w, "height": h, "frame_b64": base64.b64encode(encode_jpeg(res, 70)).decode()}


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
                        "id": cam["id"], "outputs": cam["outputs"],
                        "form": list((parse_form(cam["form"]) or {}).keys()),
                        "online": camera_status(cam)["online"], "latest": public_entry(engine.latest.get(k))})
    cfg = db.get_frigate()
    for camname in sorted(frigate.cameras if frigate else []):
        k = frigate_key(camname)
        sources.append({"key": k, "name": f"Frigate {camname}", "kind": "frigate",
                        "labels": _csv(cfg["watch_labels"]), "form": list((parse_form(cfg["form"]) or {}).keys()),
                        "outputs": cfg["outputs"],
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
        mqtt.subscribe(frigate.topic(), _frigate_cb)
        for camname in frigate.cameras:
            announce_frigate(camname)
    return saved


@app.post("/api/frigate/test")
def api_frigate_test(body: dict):
    ok, res = frigate.test(body.get("url", ""))
    return {"ok": ok, "cameras": res} if ok else {"ok": False, "error": res}


# ---------------- MQTT ----------------
class MqttIn(BaseModel):
    enabled: bool = True
    mode: str = Field(default="auto", pattern="^(auto|manual)$")
    host: str = ""
    port: int = Field(default=1883, ge=1, le=65535)
    username: str = ""
    password: str = ""
    clear_password: bool = False
    tls: bool = False
    base_topic: str = Field(default="cactus_vision", min_length=1)
    discovery_prefix: str = Field(default="homeassistant", min_length=1)


def _mqtt_public(cfg):
    d = {k: v for k, v in cfg.items() if k != "password"}
    d["has_password"] = bool(cfg.get("password"))
    auto = effective_mqtt({**cfg, "mode": "auto"})
    d["auto"] = {"host": auto["host"], "port": auto["port"], "username": auto["username"]}
    d["status"] = {"connected": bool(mqtt and mqtt.connected), "host": mqtt.host if mqtt else "",
                   "port": mqtt.port if mqtt else None, "error": mqtt.last_error if mqtt else ""}
    return d


@app.get("/api/mqtt")
def api_mqtt_get():
    return _mqtt_public(db.get_mqtt())


@app.put("/api/mqtt")
def api_mqtt_put(cfg: MqttIn):
    old = db.get_mqtt()
    if mqtt and (old["base_topic"] != cfg.base_topic or old["discovery_prefix"] != cfg.discovery_prefix):
        for cam in db.list_cameras():  # limpiar entidades publicadas con los topics viejos
            mqtt.remove(camera_key(cam["id"]))
        for camname in (frigate.cameras if frigate else []):
            mqtt.remove(frigate_key(camname))
    saved = db.set_mqtt(cfg.model_dump())
    start_mqtt()
    return _mqtt_public(saved)


@app.post("/api/mqtt/test")
def api_mqtt_test(cfg: MqttIn):
    """Prueba conectar con los datos del formulario (sin guardarlos)."""
    import paho.mqtt.client as pm

    stored = db.get_mqtt()
    if cfg.mode == "manual":
        conn = {"host": cfg.host, "port": cfg.port, "username": cfg.username,
                "password": cfg.password or stored["password"], "tls": cfg.tls}
    else:
        conn = effective_mqtt({**stored, "mode": "auto"})
    if not conn["host"]:
        return {"ok": False, "error": "Sin host: Home Assistant no informó un broker (¿está instalado Mosquitto?)"}
    done = threading.Event()
    result = {}

    def on_connect(c, u, f, rc, p=None):
        result["rc"] = rc
        done.set()

    c = pm.Client(pm.CallbackAPIVersion.VERSION2, client_id=f"cactus_vision_test_{int(time.time())}")
    if conn["username"]:
        c.username_pw_set(conn["username"], conn["password"] or None)
    if conn["tls"]:
        c.tls_set()
    c.on_connect = on_connect
    try:
        c.connect(conn["host"], int(conn["port"]), keepalive=10)
        c.loop_start()
        done.wait(6)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        c.loop_stop()
        c.disconnect()
    rc = result.get("rc")
    if rc is None:
        return {"ok": False, "error": "Sin respuesta del broker"}
    if getattr(rc, "is_failure", False):
        return {"ok": False, "error": f"Rechazado: {rc}"}
    return {"ok": True, "host": conn["host"], "port": conn["port"]}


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
