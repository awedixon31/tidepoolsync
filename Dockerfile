FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 STATE_FILE=/data/tidepoolsync_state.json

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY tidepoolsync ./tidepoolsync
RUN pip install --no-cache-dir . && useradd --create-home app && mkdir /data && chown app /data

USER app
VOLUME /data
ENTRYPOINT ["tidepoolsync"]
CMD ["--loop"]
