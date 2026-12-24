# The API and worker image for a hosted stack. Unlike backend/Dockerfile (the developer image,
# left unchanged), it installs no Ora2Pg (the project does not use it, G8), runs as a non-root
# user and carries no source mounts: the code is copied in at build time.
FROM python:3.12.8-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --create-home --uid 10001 pixelvyne
WORKDIR /code
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ /code/
COPY scripts/create_user.py /code/scripts/create_user.py
USER pixelvyne
EXPOSE 8000
# Never migrates the database: that is deploy/upgrade.sh (deploy/README.md).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--proxy-headers", "--forwarded-allow-ips=*"]
