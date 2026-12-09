"""Un hilo por cámara RTSP: lee el stream continuo y manda un frame a inferir cada `interval_s`."""
import logging
import os
import threading
import time

import cv2

log = logging.getLogger("cactus_vision.rtsp")
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp|stimeout;5000000")

ONLINE_WINDOW_S = 10


def camera_key(cam_id):
    return f"cam{cam_id}"


class RtspWorker:
    def __init__(self, cam, engine):
        self.cam = cam
        self.engine = engine
        self.key = camera_key(cam["id"])
        self.last_frame_ts = 0.0
        self.last_submit_ts = 0.0
        self.error = "Conectando…"
        self.last_frame = None
        self.paused = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"rtsp-{self.key}", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    @property
    def online(self):
        return time.time() - self.last_frame_ts < ONLINE_WINDOW_S

    def status(self):
        return {
            "online": self.online,
            "last_frame_ts": self.last_frame_ts,
            "last_submit_ts": self.last_submit_ts,
            "error": "" if self.online else self.error,
            "paused": self.paused,
        }

    def _run(self):
        backoff = 2
        while not self._stop.is_set():
            cap = cv2.VideoCapture(self.cam["url"], cv2.CAP_FFMPEG)
            if not cap.isOpened():
                self.error = "No se pudo abrir el stream"
                log.warning("[%s] %s (%s)", self.cam["name"], self.error, mask_url(self.cam["url"]))
                cap.release()
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60)
                continue
            log.info("[%s] stream conectado", self.cam["name"])
            backoff = 2
            fails = 0
            while not self._stop.is_set():
                ok, frame = cap.read()  # leer siempre para no acumular buffer
                if not ok or frame is None:
                    fails += 1
                    if fails > 25:
                        self.error = "El stream dejó de enviar frames"
                        break
                    time.sleep(0.1)
                    continue
                fails = 0
                now = time.time()
                self.last_frame_ts = now
                self.last_frame = frame
                if not self.paused and now - self.last_submit_ts >= float(self.cam["interval_s"]):
                    self.last_submit_ts = now
                    self.engine.submit(self.key, frame, self.cam, {"source": "rtsp", "camera": self.cam["name"]})
            cap.release()
            if not self._stop.is_set():
                log.warning("[%s] reconectando: %s", self.cam["name"], self.error)
                self._stop.wait(backoff)


def mask_url(url):
    """Oculta la contraseña de una URL rtsp://user:pass@host."""
    if "@" in url and "://" in url:
        scheme, rest = url.split("://", 1)
        creds, host = rest.split("@", 1)
        user = creds.split(":", 1)[0]
        return f"{scheme}://{user}:***@{host}"
    return url


def probe(url, timeout_s=8):
    """Intenta leer un frame de la URL. Devuelve (ok, frame_o_error)."""
    result = {}

    def _try():
        cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
        ok, frame = cap.read() if cap.isOpened() else (False, None)
        cap.release()
        result["v"] = (ok and frame is not None, frame)

    t = threading.Thread(target=_try, daemon=True)
    t.start()
    t.join(timeout_s)
    if "v" not in result:
        return False, "Tiempo de espera agotado"
    ok, frame = result["v"]
    return (True, frame) if ok else (False, "No se pudo leer un frame")
