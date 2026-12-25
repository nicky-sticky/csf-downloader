import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from celery import Celery, Task
from celery.schedules import crontab
from celery.signals import before_task_publish
from dotenv import load_dotenv

from csf_downloader.core.logger import ACTIVE_JOB_ID, setup_logger
from csf_downloader.db.db import JobModel, get_db
from csf_downloader.models import TaskStatus
from csf_downloader.tasks.operations import TASK_REGISTRY

_APP_ENV = os.getenv("APP_ENV", "dev").lower()
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_ENV_FILE = _PROJECT_ROOT / ".env.prod" if _APP_ENV == "prod" else _PROJECT_ROOT / ".env"
if _ENV_FILE.exists():
    load_dotenv(_ENV_FILE)
else:
    load_dotenv()

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
setup_logger(verbose=(LOG_LEVEL == "DEBUG"))
logger = logging.getLogger(__name__)

SCHEDULE_FILE = Path("schedule.json")

celery_app = Celery(
    "csf_tasks",
    broker=os.getenv("CELERY_BROKER_URL", "redis://redis:6379/0"),
    backend=os.getenv("CELERY_RESULT_BACKEND", "redis://redis:6379/0"),
)
celery_app.conf.timezone = os.getenv("TZ", "America/Chicago")
celery_app.conf.imports = ("csf_downloader.executor.backends.celery",)
celery_app.conf.broker_connection_retry_on_startup = True
celery_app.conf.worker_prefetch_multiplier = 1
celery_app.conf.task_default_queue = "celery"
celery_app.conf.task_routes = {
    "download_depot": {"queue": "downloads"},
    "verify_depot": {"queue": "downloads"},
    "download_and_verify_depot": {"queue": "downloads"},
}


# Custom Task Base - Automatically sets job context
class JobContextTask(Task):
    """Base class that ensures ACTIVE_JOB_ID is set for all tasks."""

    def __call__(self, *args: object, **kwargs: object) -> Any:
        # Celery request.id is the job_id we assigned
        job_id = getattr(self.request, "id", None)
        if job_id:
            ACTIVE_JOB_ID.set(job_id)
        return super().__call__(*args, **kwargs)


# Celery Task Wrappers
@celery_app.task(base=JobContextTask, name="scan")
def celery_scan() -> Any:
    return TASK_REGISTRY["scan"]()


@celery_app.task(base=JobContextTask, name="harvest_manifest")
def celery_harvest_manifest(*args: object, **kwargs: object) -> Any:
    return TASK_REGISTRY["harvest_manifest"](*args, **kwargs)


@celery_app.task(base=JobContextTask, name="filter_manifest")
def celery_filter_manifest(*args: object, **kwargs: object) -> Any:
    return TASK_REGISTRY["filter_manifest"](*args, **kwargs)


@celery_app.task(base=JobContextTask, name="download_depot")
def celery_download_depot(*args: object, **kwargs: object) -> Any:
    return TASK_REGISTRY["download_depot"](*args, **kwargs)


@celery_app.task(base=JobContextTask, name="verify_depot")
def celery_verify_depot(*args: object, **kwargs: object) -> Any:
    return TASK_REGISTRY["verify_depot"](*args, **kwargs)


@celery_app.task(base=JobContextTask, name="scan_and_sync")
def celery_scan_and_sync(*args: object, **kwargs: object) -> Any:
    return TASK_REGISTRY["scan_and_sync"](*args, **kwargs)


@celery_app.task(base=JobContextTask, name="harvest_and_filter_manifest")
def celery_harvest_and_filter_manifest(*args: object, **kwargs: object) -> Any:
    return TASK_REGISTRY["harvest_and_filter_manifest"](*args, **kwargs)


@celery_app.task(base=JobContextTask, name="download_and_verify_depot")
def celery_download_and_verify_depot(*args: object, **kwargs: object) -> Any:
    return TASK_REGISTRY["download_and_verify_depot"](*args, **kwargs)


@celery_app.task(base=JobContextTask, name="clean_collection")
def celery_clean_collection(*args: object, **kwargs: object) -> Any:
    return TASK_REGISTRY["clean_collection"](*args, **kwargs)


# -- Beat Signal Handlers --


@before_task_publish.connect
def on_before_task_publish(headers: dict[str, Any] | None = None, body: object = None, **kwargs: object) -> None:
    """Creates a JobModel DB record when a Celery task is published (e.g. by Celery Beat)."""
    if not headers:
        return
    task_id = headers.get("id")
    task_name = headers.get("task")
    if not task_id or not task_name:
        return

    try:
        with get_db() as db:
            # Check if record already exists to prevent duplicate key warning on manual triggers
            exists = db.query(JobModel).filter_by(id=task_id).first()
            if not exists:
                db.add(
                    JobModel(
                        id=task_id,
                        command=f"[scheduled] {task_name}",
                        category=task_name,
                        status=TaskStatus.PENDING.value,
                        created_at=time.time(),
                    )
                )
                db.commit()
    except Exception as e:
        logger.warning(f"Failed to create DB record for published task {task_id}: {e}")


# -- Beat schedule --
if SCHEDULE_FILE.exists():
    try:
        with open(SCHEDULE_FILE) as f:
            raw_schedule = json.load(f)
        compiled_schedule = {}
        for name, cfg in raw_schedule.items():
            cron_expr = cfg.get("schedule")
            cron_parts = cron_expr.split()
            compiled_schedule[name] = {
                "task": cfg["task"],
                "schedule": crontab(
                    minute=cron_parts[0],
                    hour=cron_parts[1],
                    day_of_month=cron_parts[2],
                    month_of_year=cron_parts[3],
                    day_of_week=cron_parts[4],
                ),
                "kwargs": cfg.get("kwargs", {}),
            }
        celery_app.conf.beat_schedule = compiled_schedule
    except Exception as e:
        logger.error(f"Failed to load Celery Beat schedule: {e}")
