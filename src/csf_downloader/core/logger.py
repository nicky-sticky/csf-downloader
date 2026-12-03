import contextvars
import logging
import logging.config
import logging.handlers
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
LOG_DIR = PROJECT_ROOT / "logs"
JOB_LOG_DIR = LOG_DIR / "jobs"

MAX_BYTES: int = 5 * 1024 * 1024
BACKUP_COUNT: int = 5

SIMPLE_FORMAT: str = "%(levelname)s: %(message)s"
DETAILED_FORMAT: str = "%(asctime)s %(levelname)-8s [%(name)s] [job=%(job_id)s] %(message)s"
JOB_FORMAT: str = "%(asctime)s %(levelname)-8s %(name)s - %(message)s"

ACTIVE_JOB_ID = contextvars.ContextVar("active_job_id", default=None)

_subscribers: list[Callable[..., Any]] = []
_subscribers_lock: threading.Lock = threading.Lock()
_job_handlers: dict[str, logging.Handler] = {}
_job_lock = threading.Lock()


def subscribe(callback: Callable[..., Any]) -> None:
    """Register a callback to receive record frames for active jobs."""
    with _subscribers_lock:
        _subscribers[:] = [
            s for s in _subscribers if (s.__module__, s.__name__) != (callback.__module__, callback.__name__)
        ]
        _subscribers.append(callback)


def close_job_logger(job_id: str) -> None:
    """Close and remove the file handler for the completed job to release resources."""
    with _job_lock:
        handler = _job_handlers.pop(job_id, None)
        if handler:
            handler.close()


class ContextFilter(logging.Filter):
    """Enriches log records with active job tracing context."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.job_id = ACTIVE_JOB_ID.get() or "-"
        return True


class JobRoutingHandler(logging.Handler):
    """Bridge handler that dynamically routes records to job log files and registered subscribers."""

    def emit(self, record: logging.LogRecord) -> None:
        job_id = ACTIVE_JOB_ID.get()
        if not job_id or record.name.startswith("jobs"):
            return

        msg = self.format(record)

        # Get or create FileHandler for this job and emit under _job_lock to avoid closing mid-emit.
        with _job_lock:
            handler = _job_handlers.get(job_id)
            if not handler:
                JOB_LOG_DIR.mkdir(parents=True, exist_ok=True)
                log_file = JOB_LOG_DIR / f"{job_id}.log"
                handler = logging.FileHandler(str(log_file), encoding="utf-8", delay=False)
                handler.setFormatter(logging.Formatter(JOB_FORMAT))
                _job_handlers[job_id] = handler
            try:
                handler.emit(record)
            except Exception:
                self.handleError(record)

        # Dispatch to registered subscribers (SSE telemetry queues)
        with _subscribers_lock:
            subscribers = list(_subscribers)
        for callback in subscribers:
            try:
                callback(job_id, msg, record)
            except Exception:
                self.handleError(record)


def build_logging_config(verbose: bool = False) -> dict[str, Any]:
    """Build a logging configuration dict for dictConfig."""
    level = "DEBUG" if verbose else "INFO"

    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {
            "context": {"()": ContextFilter},
        },
        "formatters": {
            "simple": {"format": SIMPLE_FORMAT},
            "detailed": {"format": DETAILED_FORMAT},
            "job": {"format": JOB_FORMAT},
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "level": level,
                "formatter": "simple",
                "filters": ["context"],
                "stream": "ext://sys.stdout",
            },
            "file": {
                "class": "logging.handlers.RotatingFileHandler",
                "level": level,
                "formatter": "detailed",
                "filters": ["context"],
                "filename": str(LOG_DIR / "app.log"),
                "maxBytes": MAX_BYTES,
                "backupCount": BACKUP_COUNT,
                "encoding": "utf-8",
            },
            "job_routing": {
                "()": f"{__name__}.JobRoutingHandler",
                "level": level,
                "formatter": "job",
                "filters": ["context"],
            },
        },
        "loggers": {
            "csf_downloader": {
                "level": level,
                "handlers": ["console", "file", "job_routing"],
                "propagate": False,
            },
            "cli": {
                "level": level,
                "handlers": ["console", "file"],
                "propagate": False,
            },
            "endpoint": {
                "level": level,
                "handlers": ["console", "file"],
                "propagate": False,
            },
            "db": {
                "level": level,
                "handlers": ["console", "file"],
                "propagate": False,
            },
            "__main__": {
                "level": level,
                "handlers": ["console", "file"],
                "propagate": False,
            },
            "uvicorn.access": {"level": "WARNING", "propagate": True},
        },
        "root": {
            "level": "WARNING",
            "handlers": ["console"],
        },
    }


_configured: bool = False


def setup_logger(verbose: bool = False) -> logging.Logger:
    """Configure console, rotating file, and job-routing logging."""
    global _configured
    if _configured:
        return logging.getLogger()

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.config.dictConfig(build_logging_config(verbose=verbose))
    _configured = True
    return logging.getLogger()
