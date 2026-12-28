"""Celery application.

Started by docker-compose as:
    celery -A app.worker:celery_app worker --loglevel=info --concurrency=2
"""

from celery import Celery
from celery.signals import setup_logging as celery_setup_logging

from app.config import settings
from app.observability import setup_logging
from app.upload_schema import upload_schema, warn_about_placeholder

upload_schema(settings)             # an ORACLE_USER no run could use stops the worker here


@celery_setup_logging.connect
def _logging(**_kwargs) -> None:   # the worker logs like the API: redacted, JSON outside development
    setup_logging()
    warn_about_placeholder(settings)

celery_app = Celery(
    "pixelvyne",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
    include=["app.orchestration.tasks"],
)

celery_app.conf.update(
    task_acks_late=True,            # a task killed mid-run is redelivered, not lost
    broker_connection_retry_on_startup=True,   # Redis not up yet (or restarting): keep trying, never exit
    worker_prefetch_multiplier=1,   # long jobs: take one at a time
    task_time_limit=900,            # hard stop at 15 minutes
    task_soft_time_limit=840,
    task_track_started=True,
    result_expires=60 * 60 * 24,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="Asia/Kolkata",
)
