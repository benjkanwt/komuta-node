# Chain node image: sing-box (dual VLESS+WS inbounds, chained WireGuard)
# behind a tiny WS-path router. No secrets are baked in; all credentials
# are injected via environment variables at deploy time (see README.md).
#
# sing-box version is pinned. Bump deliberately, re-run local validation,
# and publish under a new image tag (never overwrite :latest from here).

ARG SING_BOX_VERSION=1.14.3

# ---- stage 1: fetch the official sing-box release binary ----
FROM debian:bookworm-slim AS singbox
ARG SING_BOX_VERSION
ARG TARGETARCH=amd64
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL -o /tmp/sing-box.tar.gz \
      "https://github.com/SagerNet/sing-box/releases/download/v${SING_BOX_VERSION}/sing-box-${SING_BOX_VERSION}-linux-${TARGETARCH}.tar.gz" \
 && tar -xzf /tmp/sing-box.tar.gz -C /tmp \
 && install -m 0755 "/tmp/sing-box-${SING_BOX_VERSION}-linux-${TARGETARCH}/sing-box" /usr/local/bin/sing-box \
 && /usr/local/bin/sing-box version

# ---- stage 2: runtime ----
FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates python3 \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --no-create-home --shell /usr/sbin/nologin app
COPY --from=singbox /usr/local/bin/sing-box /usr/local/bin/sing-box
WORKDIR /app
COPY gen_config.py ws_router.py entrypoint.sh ./
RUN chmod 0755 entrypoint.sh gen_config.py ws_router.py
USER app
# Hostly injects $PORT (8080 for this service); EXPOSE is documentation.
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import os,socket; socket.create_connection(('127.0.0.1', int(os.environ.get('PORT','8080'))), 3).close()"
ENTRYPOINT ["/app/entrypoint.sh"]
