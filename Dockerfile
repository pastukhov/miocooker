FROM python:3.12-slim

# What the image is, and what finds its /metrics for a Prometheus or VictoriaMetrics
# agent that discovers containers by their labels. The port is the page's; the
# adapter is labelled with its own port in the compose file.
LABEL org.opencontainers.image.title="miocooker" \
      org.opencontainers.image.description="Xiaomi IH rice cooker over local miIO for MQTT, Home Assistant, Yandex Smart Home and a web page" \
      org.opencontainers.image.authors="Artem Pastukhov" \
      org.opencontainers.image.source="https://github.com/pastukhov/miocooker" \
      org.opencontainers.image.url="https://github.com/pastukhov/miocooker#readme" \
      org.opencontainers.image.documentation="https://github.com/pastukhov/miocooker#readme" \
      org.opencontainers.image.licenses="GPL-3.0-only" \
      prometheus.io/scrape="true" \
      prometheus.io/port="8098" \
      prometheus.io/path="/metrics" \
      prometheus.io/scheme="http"

WORKDIR /app
COPY pyproject.toml LICENSE NOTICE ./
COPY src/ src/
RUN pip install --no-cache-dir .

ENTRYPOINT ["miocooker"]
CMD ["-c", "/config/config.toml", "mqtt"]
