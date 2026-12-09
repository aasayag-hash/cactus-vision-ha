> **⚠ Este repositorio se mudó a [aasayag-hash/ha-addons](https://github.com/aasayag-hash/ha-addons)** y ya no se actualiza.
> En Home Assistant agregá ese repositorio en lugar de este.

# Cactus Vision para Home Assistant

Analiza cámaras locales con [Mirage](https://cactuscompute.com/blog/mirage), el modelo de visión de 22 MB de [Cactus](https://github.com/cactus-compute/cactus), y publica en Home Assistant lo que ve.

- **Cámaras RTSP**: se agregan desde la web y cada una tiene su propia frecuencia de análisis ("1 frame cada N segundos").
- **Frigate**: analiza el snapshot de cada evento nuevo de Frigate, una sola vez por evento.
- **Web de gestión** dentro de HA (ingress):
  - Tabla de cámaras con fondo verde si se está recibiendo el stream y rojo si no.
  - Botones para ver, editar y borrar cada cámara.
  - Vista **Live** con el frame analizado, cajas, máscaras y etiquetas `objeto %`, la descripción y el JSON completo.
- **Dos formas de llegar a HA** (se pueden usar juntas):
  - **MQTT Discovery**: las entidades aparecen solas.
  - **Integración custom** (HACS): entidades nativas, una entidad `image` con la imagen anotada, el evento `cactus_vision_detection` y servicios.

## Instalación

### 1. Add-on
1. En HA, entrá a **Ajustes → Complementos → Tienda → ⋮ → Repositorios** y agregá `https://github.com/aasayag-hash/cactus-vision-ha`.
2. Instalá **Cactus Vision** e inicialo. La primera vez descarga el motor y los pesos de Mirage (unos 25 MB) y los guarda en `/data/cache`.
3. Abrí **Cactus Vision** desde el panel lateral.

Si el add-on Mosquitto está instalado, el broker MQTT se toma solo. Si no, configuralo en la pestaña **MQTT** de la web.

Arquitecturas soportadas: `amd64` y `aarch64` (Raspberry Pi 4/5, mini PC).

### 2. Integración (opcional, recomendada)
1. En HACS, entrá a **⋮ → Repositorios personalizados**, agregá esta URL con tipo **Integración** e instalá **Cactus Vision**. Después reiniciá HA.
2. Con el add-on corriendo, HA muestra **"Nuevo dispositivo descubierto: Cactus Vision"**: confirmá. Si no aparece, agregala a mano desde **Ajustes → Dispositivos → Agregar integración → Cactus Vision** con la URL `http://<hostname-del-addon>:8099`. El hostname aparece en la página del add-on.

## Uso

### Página de cámara
Al hacer clic en una fila (o en **Editar**) se abre una pestaña con la vista previa en vivo y las detecciones superpuestas. Al lado está toda la configuración de la cámara, en tres secciones:
- **General**: nombre, URL, intervalo, idioma y si está habilitada.
- **Detección**: objetos a vigilar, score mínimo y formulario.
- **Salidas**: qué se manda a Home Assistant.
  - Destinos: MQTT, el evento `cactus_vision_detection` y la imagen anotada.
  - Qué entidades se crean.
  - Qué información del modelo va como atributos: líneas, escena, objetos, OCR, relaciones, razonamiento o el **JSON completo**.
  - Presets **Todo / Básico / Mínimo**.
  - Una vista de **lo que se publica** con el último análisis.

### MQTT
En la pestaña **MQTT** elegís el broker: el **automático** (el que informa HA, normalmente Mosquitto) o uno **manual** (host, puerto, usuario, contraseña, TLS). También podés cambiar el topic base y el prefijo de discovery. **Probar conexión** valida los datos sin guardarlos, y **Guardar** reconecta en el momento.

### Agregar una cámara RTSP
**+ Agregar cámara** pide estos datos:

| Campo | Ejemplo | Para qué |
|---|---|---|
| URL RTSP | `rtsp://user:clave@192.168.1.50:554/stream1` | Conviene usar el substream: Mirage trabaja internamente en baja resolución. |
| 1 frame cada (s) | `5` | Cuántos frames se analizan. Debajo se muestra el equivalente en frames por minuto. |
| Idioma | `es` | Idioma de la descripción y de los nombres de objetos. |
| Objetos a vigilar | `persona,auto,perro` | Crea un `binary_sensor` por objeto, que se enciende si Mirage lo detecta. |
| Formulario (JSON) | ver abajo | Preguntas cerradas a la imagen. Cada campo es un sensor. |

**Probar stream** verifica la URL antes de guardar.

Formulario de ejemplo:
```json
{
  "porton": {"enum": ["abierto", "cerrado"]},
  "personas": {"type": "integer", "minimum": 0, "maximum": 10}
}
```
Mirage acepta campos `enum` y `integer` con `minimum`/`maximum`. No acepta `boolean`: para sí/no usá `{"enum": ["si","no"]}`.

### Frigate
En la pestaña **Frigate** activás la función y completás:
- La URL de Frigate. Para el add-on oficial es `http://ccab4aaf-frigate:5000`; con **Probar conexión** podés verificarla.
- Opcionalmente, qué cámaras y labels de Frigate disparan el análisis.

Por cada evento `new` en `frigate/events` se baja `/api/events/<id>/snapshot.jpg`, se analiza una vez y se crea el dispositivo **Cactus Vision Frigate &lt;cámara&gt;**.

### Entidades por cámara
- `sensor.*_descripcion`: resumen. Los atributos traen las líneas de texto, la escena, los objetos, el texto leído por OCR y las relaciones.
- `sensor.*_objetos`: cantidad de objetos detectados.
- `sensor.*_latencia` (diagnóstico).
- `binary_sensor.*_<objeto>`: uno por cada objeto vigilado.
- `binary_sensor.*_stream`: indica si el RTSP está conectado.
- `sensor.*_<campo>`: uno por cada campo del formulario.
- `image.*_ultimo_analisis`: frame con las cajas dibujadas. Solo con la integración.

### Automatización de ejemplo
```yaml
trigger:
  - platform: event
    event_type: cactus_vision_detection
    event_data:
      camera: Entrada
condition: "{{ trigger.event.data.labels.persona }}"
action:
  - service: notify.mobile_app_telefono
    data:
      message: "{{ trigger.event.data.description }}"
```

### Servicios (integración)
- `cactus_vision.analyze_now`: analiza ya el último frame de una cámara.
- `cactus_vision.add_camera` / `cactus_vision.remove_camera`.

## Rendimiento
Mirage corre en la CPU. Como referencia, una laptop x86 con Windows tarda entre 1,5 y 3,5 s por imagen. Todo pasa por una sola cola: si la cola crece, la web lo avisa y conviene aumentar el intervalo de las cámaras. Mientras una cámara tiene un frame pendiente, los frames nuevos lo reemplazan, así que nunca se acumula atraso.

## API del add-on
`GET/POST /api/cameras`, `PUT/DELETE /api/cameras/{id}`, `POST /api/cameras/{id}/analyze`, `POST /api/cameras/{id}/pause?paused=true`, `POST /api/test`, `GET /api/state`, `GET /api/results/{key}[/frame.jpg|/annotated.jpg]`, `POST /api/analyze` (cuerpo = imagen), `GET/PUT /api/frigate`, `GET/PUT /api/mqtt`, `POST /api/mqtt/test`, `GET /api/cameras/{id}/preview.jpg`, `GET /api/stats`, `WS /ws/events`.

## Desarrollo local
```bash
cd cactus_vision
pip install -r requirements.txt
CV_DB=./dev.db MQTT_HOST=127.0.0.1 uvicorn app.main:app --port 8099
```
Enlaces directos: `#live=cam1` (vista Live) y `#cam=1` (página de la cámara).

## Licencia
Apache-2.0. Cactus y Mirage son de Cactus Compute (Apache-2.0). Este proyecto no está afiliado a Cactus Compute.
