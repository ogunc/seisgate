# seisgate API image (docs/api.md#running-with-docker).
# Stage 1 builds wheels for seisgate and its runtime dependencies; stage 2 installs only those
# wheels (no compilers, no dev dependencies) and runs uvicorn as a non root user.
# No credentials go into the image: provider credentials arrive per request.

FROM python:3.12-slim AS build
WORKDIR /src
RUN pip install --no-cache-dir --upgrade pip
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip wheel --no-cache-dir --wheel-dir /wheels .

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
RUN useradd --system --uid 10001 --create-home --home-dir /home/seisgate seisgate
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels
USER seisgate
WORKDIR /home/seisgate
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"]
CMD ["uvicorn", "seisgate.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
