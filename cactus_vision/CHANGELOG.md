# Changelog

## 0.2.1
- Seguridad: la API ya no devuelve la contraseña de las URLs RTSP (solo la versión enmascarada); al editar se conserva la guardada.
- Las cámaras de Frigate vistas se guardan y se re-anuncian tras reiniciar.
- Al cambiar topics MQTT se limpian también las entidades de Frigate.
- Plantillas MQTT robustas ante comillas en labels/campos y formularios vacíos.

## 0.2.0
- Página propia por cámara (clic en la fila o "Editar"): vista previa en vivo con detecciones superpuestas y toda su configuración (General, Detección, Salidas).
- Salidas configurables por cámara: destinos (MQTT, evento, imagen), qué entidades crear, qué atributos del modelo publicar (o el JSON completo), score mínimo, presets Todo/Básico/Mínimo y vista de "lo que se publica".
- Pestaña MQTT: broker automático (HA) o manual (host, puerto, usuario, contraseña, TLS), topic base y prefijo de discovery, prueba de conexión y reconexión en vivo. Se quitan las opciones MQTT de la configuración del add-on.
- La integración respeta las salidas de cada cámara.

## 0.1.0
- Primera versión: cámaras RTSP con intervalo por cámara, modo Frigate, web de gestión con vista Live, MQTT Discovery y discovery para la integración.
