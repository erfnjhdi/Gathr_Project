# One image for the API and the worker. Build context is this folder.
# The demo console is a single static page, so there is no Node build stage yet; the React
# console (Part B) adds one that builds into frontend/ before the final stage copies it.

FROM python:3.10-slim AS deps
WORKDIR /build
COPY backend/requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.10-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=deps /install /usr/local
RUN useradd --system --uid 10001 --no-create-home gathr
WORKDIR /srv/gathr
COPY backend/app backend/app
COPY backend/migrations backend/migrations
COPY backend/alembic.ini backend/alembic.ini
COPY backend/scripts/start_api.sh backend/scripts/start_api.sh
COPY frontend frontend
COPY evidence evidence
WORKDIR /srv/gathr/backend
USER gathr
EXPOSE 8000
# No reload, no dev server. Applies migrations, then serves.
CMD ["sh", "scripts/start_api.sh"]
