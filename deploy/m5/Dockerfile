FROM docker:cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25 AS dockercli
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
RUN pip install --no-cache-dir uv==0.9.30
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --extra service --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --extra service --no-editable
COPY deploy/build_sdk.py ./deploy/build_sdk.py
RUN SOURCE_DATE_EPOCH=1704067200 python -m deploy.build_sdk --out-dir /app/sdk
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ARG REDRAG_RELEASE_SHA=local
LABEL org.opencontainers.image.revision=$REDRAG_RELEASE_SHA
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=build /app/.venv /app/.venv
COPY --from=build /app/sdk /app/sdk
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
ENTRYPOINT ["python", "-m", "redrag.service.deployment", "--config", "/run/redrag/runtime.json"]
