FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY protect_remote protect_remote
RUN pip install --no-cache-dir --no-compile --target /app .

FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PROTECT_REMOTE_CONFIG=/config/config.yaml
COPY --from=build /app /app
RUN mkdir /config /backup && chown 1000:1000 /config /backup
USER 1000:1000
VOLUME ["/config", "/backup"]
EXPOSE 8080
HEALTHCHECK --interval=60s --start-period=30s CMD ["python", "-m", "protect_remote.health"]
CMD ["python", "-m", "protect_remote"]
