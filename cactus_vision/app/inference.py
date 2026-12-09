"""Motor de inferencia: una sola instancia de Mirage y una cola deduplicada por fuente.

Cada fuente (cámara RTSP o cámara de Frigate) tiene una "key". Si llega un frame nuevo
de una fuente que ya tiene uno pendiente, el viejo se descarta: nunca se acumula atraso.
"""
import base64
import json
import logging
import threading
import time

import cv2
import numpy as np

log = logging.getLogger("cactus_vision.inference")

PALETTE = [(80, 200, 255), (120, 230, 120), (255, 160, 90), (230, 120, 230), (90, 120, 255),
           (240, 220, 90), (120, 220, 220), (255, 110, 140)]


def parse_form(text):
    """Convierte el texto del formulario (JSON) en dict, o None si está vacío/ inválido."""
    if not text or not text.strip():
        return None
    try:
        form = json.loads(text)
        return form if isinstance(form, dict) and form else None
    except ValueError:
        log.warning("Formulario inválido, se ignora: %s", text)
        return None


def description_lines(result):
    """Arma las líneas de texto legibles (como el panel DESCRIPTION del sandbox)."""
    lines = []
    # 1ª línea en el idioma pedido: escena + objetos (el "reasoning" de Mirage viene en inglés)
    scene = result.get("scene") or {}
    head = ", ".join(str(v) for v in scene.values() if v)
    objs = summarize_objects(result)
    if objs:
        objtxt = ", ".join(f"{n} ×{c}" if c > 1 else n for n, c in objs.items())
        head = f"{head} · {objtxt}" if head else objtxt
    if head:
        lines.append(head)
    reasoning = result.get("reasoning")
    if isinstance(reasoning, str):
        parts = [p.strip() for p in reasoning.split("|")]
        lines.extend(p for p in parts if p and not p.startswith("lang:"))
    for t in result.get("text") or []:
        txt = t.get("text") if isinstance(t, dict) else t
        if txt:
            lines.append(f'texto: "{txt}"')
    return lines


def annotate(frame_bgr, result):
    """Dibuja bboxes, máscaras y etiquetas sobre el frame (para la entidad image de HA)."""
    img = frame_bgr.copy()
    h, w = img.shape[:2]
    for obj in result.get("objects") or []:
        color = PALETTE[(obj.get("id", 0) or 0) % len(PALETTE)]
        for poly in obj.get("mask") or []:
            if isinstance(poly, list) and len(poly) >= 6:
                pts = np.array(poly, dtype=np.float32).reshape(-1, 2)
                pts[:, 0] *= w / 1000.0
                pts[:, 1] *= h / 1000.0
                cv2.polylines(img, [pts.astype(np.int32)], True, color, 1)
        bbox = obj.get("bbox")
        if bbox and len(bbox) == 4:
            x1, y1, x2, y2 = int(bbox[0] * w / 1000), int(bbox[1] * h / 1000), int(bbox[2] * w / 1000), int(bbox[3] * h / 1000)
            cv2.rectangle(img, (x1, y1), (x2, y2), color, 2)
            label = f"{obj.get('name', '?')} {int(round((obj.get('score') or 0) * 100))}%"
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            cv2.rectangle(img, (x1, max(0, y1 - th - 6)), (x1 + tw + 6, y1), (20, 20, 20), -1)
            cv2.putText(img, label, (x1 + 3, y1 - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
    return img


def encode_jpeg(frame_bgr, quality=80):
    ok, buf = cv2.imencode(".jpg", frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else b""


class Engine:
    def __init__(self):
        self._vision = None
        self._cond = threading.Condition()
        self._infer_lock = threading.RLock()
        self._pending = {}  # key -> (frame_bgr, opts, meta)
        self._order = []
        self.latest = {}  # key -> dict con resultado
        self.listeners = []  # callables(key, entry)
        self.stats = {"count": 0, "avg_ms": 0.0, "errors": 0, "last_error": "", "ready": False}
        self._thread = threading.Thread(target=self._run, name="inference", daemon=True)

    def start(self):
        self._thread.start()

    def queue_size(self):
        with self._cond:
            return len(self._pending)

    def submit(self, key, frame_bgr, opts, meta=None):
        with self._cond:
            if key not in self._pending:
                self._order.append(key)
            self._pending[key] = (frame_bgr, opts, meta or {})
            self._cond.notify()

    def _load(self):
        import cactus  # import tardío: descarga motor y pesos en el primer uso

        log.info("Cargando Mirage...")
        self._vision = cactus.Mirage()
        self.stats["ready"] = True
        log.info("Mirage listo")

    def preload(self):
        try:
            with self._infer_lock:
                if self._vision is None:
                    self._load()
        except Exception as e:
            self.stats["last_error"] = f"No se pudo cargar Mirage: {e}"
            log.exception("Fallo al cargar Mirage")

    def infer(self, frame_bgr, language="es", form=None):
        """Inferencia síncrona (usada por el worker y por /api/analyze)."""
        with self._infer_lock:
            return self._infer(frame_bgr, language, form)

    def _infer(self, frame_bgr, language, form):
        if self._vision is None:
            self._load()
        rgb = np.ascontiguousarray(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB))
        t0 = time.time()
        result = self._vision.describe(
            rgb, fields=["bbox", "score", "mask"], mask_format="polygons", language=language or None
        )
        if form:
            try:
                ext = self._vision.extract(rgb, form, language=language or None)
                result["form"] = ext.get("form", {})
            except Exception as e:  # el formulario del usuario puede ser inválido
                result["form_error"] = str(e)
        return result, (time.time() - t0) * 1000.0

    def _run(self):
        while True:
            with self._cond:
                while not self._order:
                    self._cond.wait()
                key = self._order.pop(0)
                frame, opts, meta = self._pending.pop(key)
            try:
                result, ms = self.infer(frame, opts.get("language", "es"), parse_form(opts.get("form")))
            except Exception as e:
                self.stats["errors"] += 1
                self.stats["last_error"] = str(e)
                log.exception("Error de inferencia en %s", key)
                continue
            outputs = opts.get("outputs") or {}
            min_score = float(outputs.get("min_score") or 0)
            if min_score > 0:
                result["objects"] = [o for o in result.get("objects") or [] if (o.get("score") or 0) >= min_score]
            n = self.stats["count"]
            self.stats["avg_ms"] = (self.stats["avg_ms"] * min(n, 49) + ms) / (min(n, 49) + 1)
            self.stats["count"] = n + 1
            entry = {
                "key": key,
                "ts": time.time(),
                "latency_ms": round(ms, 1),
                "result": result,
                "lines": description_lines(result),
                "jpeg": encode_jpeg(frame),
                "annotated": encode_jpeg(annotate(frame, result)),
                "meta": meta,
                "labels": opts.get("labels", ""),
                "outputs": outputs,
            }
            self.latest[key] = entry
            for cb in list(self.listeners):
                try:
                    cb(key, entry)
                except Exception:
                    log.exception("Listener falló")


def public_entry(entry, with_image=False):
    """Versión serializable de un resultado (para API/WebSocket)."""
    if not entry:
        return None
    d = {k: entry[k] for k in ("key", "ts", "latency_ms", "result", "lines", "meta")}
    d["outputs"] = entry.get("outputs") or {}
    d["objects"] = summarize_objects(entry["result"])
    if with_image:
        d["frame_b64"] = base64.b64encode(entry["jpeg"]).decode()
    return d


def summarize_objects(result):
    counts = {}
    for o in result.get("objects") or []:
        n = str(o.get("name", "?")).lower()
        counts[n] = counts.get(n, 0) + 1
    return counts


def label_present(result, label):
    label = label.strip().lower()
    return any(label in str(o.get("name", "")).lower() for o in result.get("objects") or [])
