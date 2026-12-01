FROM node:22-alpine AS web
WORKDIR /web/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS package
WORKDIR /build
COPY pyproject.toml ./
COPY src/ ./src/
COPY --from=web /web/src/agent_harness/web/dist ./src/agent_harness/web/dist
RUN python -m pip wheel --no-deps --wheel-dir /wheels .

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.lock.txt ./
RUN python -m pip install --no-cache-dir -r requirements.lock.txt
COPY --from=package /wheels /wheels
RUN python -m pip install --no-cache-dir --no-deps /wheels/*.whl && rm -rf /wheels     && useradd --create-home --uid 10001 harness && mkdir /app/runtime && chown harness:harness /app/runtime
COPY harness.yaml ./
COPY skills/ ./skills/
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright HARNESS_BROWSER_CHANNEL=chromium
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources && python -m playwright install --with-deps chromium
USER harness
EXPOSE 8766
HEALTHCHECK --interval=10s --timeout=5s --start-period=40s --retries=6   CMD python -c "import json,urllib.request; d=json.load(urllib.request.urlopen('http://127.0.0.1:8766/health/ready',timeout=3)); assert d['status']=='ready' and all(d['components'].values())"
CMD ["python","-m","agent_harness.cli","--config","/app/harness.yaml","serve","--host","0.0.0.0","--port","8766"]
