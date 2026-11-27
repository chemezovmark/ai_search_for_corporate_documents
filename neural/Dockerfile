FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app

COPY neural/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY --chown=app:app neural neural

USER 10001:10001

EXPOSE 8080

ENTRYPOINT ["gunicorn"]
CMD ["--bind", "0.0.0.0:8080", "--threads", "4", "--timeout", "600", "--access-logfile", "-", "--error-logfile", "-", "neural.api:app"]