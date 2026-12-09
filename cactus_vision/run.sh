#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
set -e

export CV_LOG_LEVEL="$(bashio::config 'log_level')"

if bashio::config.has_value 'mqtt_host'; then
    export MQTT_HOST="$(bashio::config 'mqtt_host')"
    export MQTT_PORT="$(bashio::config 'mqtt_port')"
    export MQTT_USER="$(bashio::config 'mqtt_user')"
    export MQTT_PASSWORD="$(bashio::config 'mqtt_password')"
elif bashio::services.available 'mqtt'; then
    export MQTT_HOST="$(bashio::services mqtt 'host')"
    export MQTT_PORT="$(bashio::services mqtt 'port')"
    export MQTT_USER="$(bashio::services mqtt 'username')"
    export MQTT_PASSWORD="$(bashio::services mqtt 'password')"
else
    bashio::log.warning "No hay broker MQTT: solo web + integración"
fi

mkdir -p /data/cache
bashio::log.info "Iniciando Cactus Vision en :8099"
exec uvicorn app.main:app --host 0.0.0.0 --port 8099 --log-level "${CV_LOG_LEVEL}"
