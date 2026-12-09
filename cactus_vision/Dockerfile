ARG BUILD_FROM
FROM ${BUILD_FROM}

ENV PYTHONUNBUFFERED=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    HF_HOME=/data/cache/hf \
    XDG_CACHE_HOME=/data/cache \
    CACTUS_TELEMETRY=0 \
    CV_DB=/data/cactus_vision.db

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY app /srv/app
COPY run.sh /run.sh
RUN chmod a+x /run.sh

WORKDIR /srv
CMD [ "/run.sh" ]
