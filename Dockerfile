FROM python:3.12-slim AS common
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
FROM common AS inference
COPY neural/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY neural neural
USER 65534
CMD ["gunicorn","-b","0.0.0.0:8100","--threads","4","--timeout","600","--access-logfile","-","--error-logfile","/dev/stdout","neural.api:app"]
FROM common AS controller
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils && rm -rf /var/lib/apt/lists/*
COPY controller/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY controller controller
COPY knowledge knowledge
COPY neural neural
COPY web web
COPY manage.py openapi.yml ./
COPY *.docx /app/seed/
ENV SEED_DIR=/app/seed
USER 65534
CMD ["gunicorn","-b","0.0.0.0:8000","--workers","2","--threads","4","--timeout","600","--access-logfile","-","--error-logfile","/dev/stdout","controller.api:app"]
