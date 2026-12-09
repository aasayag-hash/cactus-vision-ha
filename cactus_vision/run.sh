#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
set -e

export CV_LOG_LEVEL="$(bashio::config 'log_level')"

# Broker que informa HA (modo "auto"). El modo manual se configura en la web, pestaña MQTT.
if bashio::services.available 'mqtt'; then
    export MQTT_HOST="$(bashio::services mqtt 'host')"
    export MQTT_PORT="$(bashio::services mqtt 'port')"
    export MQTT_USER="$(bashio::services mqtt 'username')"
    export MQTT_PASSWORD="$(bashio::services mqtt 'password')"
else
    bashio::log.warning "HA no informa un broker MQTT: configuralo en la web (pestaña MQTT)"
fi

mkdir -p /data/cache
bashio::log.info "Iniciando Cactus Vision en :8099"
exec uvicorn app.main:app --host 0.0.0.0 --port 8099 --log-level "${CV_LOG_LEVEL}"
