FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    SEED_DIR=/app/seed

RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app

COPY controller/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY --chown=app:app controller controller
COPY --chown=app:app knowledge knowledge
COPY --chown=app:app neural neural
COPY --chown=app:app web web
COPY --chown=app:app manage.py openapi.yml ./
COPY --chown=app:app *.docx /app/seed/
COPY --chown=app:app --chmod=755 controller/entrypoint.sh /usr/local/bin/entrypoint.sh

USER 10001:10001

EXPOSE 8080

ENTRYPOINT ["entrypoint.sh"]
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "2", "--threads", "4", "--timeout", "600", "--access-logfile", "-", "--error-logfile", "-", "controller.api:app"]