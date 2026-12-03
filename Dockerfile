FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml LICENSE NOTICE ./
COPY src/ src/
RUN pip install --no-cache-dir .

ENTRYPOINT ["miocooker"]
CMD ["-c", "/config/config.toml", "mqtt"]
