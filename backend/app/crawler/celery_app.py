"""Queue configuration; importing it never schedules a public-source fetch."""

from celery import Celery
from app.config import settings

celery_app = Celery("fund_crawler", broker=settings.celery_broker_url,
                    backend=settings.celery_result_backend, include=["app.crawler.tasks"])
celery_app.conf.update(
    task_always_eager=settings.crawler_eager, task_eager_propagates=True,
    task_store_eager_result=False, task_serializer="json", result_serializer="json", accept_content=["json"],
    task_acks_late=True, task_reject_on_worker_lost=True, worker_prefetch_multiplier=1,
    broker_transport_options={"visibility_timeout": 180},
    result_backend_transport_options={"visibility_timeout": 180}, visibility_timeout=180,
    task_routes={"app.crawler.tasks.execute_http": {"queue": "http"},
                 "app.crawler.tasks.execute_browser": {"queue": "browser"},
                 "app.crawler.tasks.cleanup_artifacts": {"queue": "http"}},
    beat_schedule={"crawler-artifact-retention": {"task": "app.crawler.tasks.cleanup_artifacts", "schedule": 3600.0}},
    timezone="UTC", enable_utc=True,
)
app = celery_app
