import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Column, Float, Integer, String, Text, create_engine, event, inspect, text
from sqlalchemy.orm import Session, declarative_base, sessionmaker

logger = logging.getLogger("db")

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    db_dir = Path(__file__).resolve().parent / "data"
    db_dir.mkdir(parents=True, exist_ok=True)
    db_path = db_dir / "jobs.db"
    DATABASE_URL = f"sqlite:///{db_path}"

connect_args: dict[str, object] = {}
engine_kwargs: dict[str, object] = {"pool_pre_ping": True}
if DATABASE_URL.startswith("sqlite"):
    connect_args = {"check_same_thread": False, "timeout": 30}
else:
    connect_args = {
        "keepalives": 1,
        "keepalives_idle": 30,
        "keepalives_interval": 10,
        "keepalives_count": 5,
    }
    engine_kwargs["pool_recycle"] = 1800

engine = create_engine(DATABASE_URL, connect_args=connect_args, **engine_kwargs)
if DATABASE_URL.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _configure_sqlite_connection(dbapi_conn: Any, _connection_record: Any) -> None:
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA busy_timeout=5000")
        finally:
            cursor.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class JobModel(Base):
    """Database model representing background/local tasks and execution state."""

    __tablename__ = "jobs"

    id = Column(String, primary_key=True, index=True)
    command = Column(String, nullable=False)
    category = Column(String, nullable=False, index=True)
    lock_group = Column(String, nullable=True, index=True)
    status = Column(String, default="pending", index=True)
    exit_code = Column(Integer, nullable=True)
    created_at = Column(Float, default=time.time, index=True)
    started_at = Column(Float, nullable=True)
    finished_at = Column(Float, nullable=True)
    error_message = Column(Text, nullable=True)


_JOBS_SCHEMA_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("lock_group", "VARCHAR"),
    ("started_at", "FLOAT"),
    ("error_message", "TEXT"),
)


def _ensure_jobs_columns() -> None:
    """Apply idempotent ALTER TABLE migrations and index checks for JobModel."""
    inspector = inspect(engine)
    if not inspector.has_table("jobs"):
        return
    existing = {col["name"] for col in inspector.get_columns("jobs")}
    missing = [(name, sql_type) for name, sql_type in _JOBS_SCHEMA_MIGRATIONS if name not in existing]
    with engine.begin() as conn:
        for name, sql_type in missing:
            conn.execute(text(f"ALTER TABLE jobs ADD COLUMN {name} {sql_type}"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_jobs_created_at ON jobs (created_at)"))


def init_db(max_retries: int = 30, retry_delay: float = 2.0) -> None:
    """Initializes the database schema and creates all tables with connection retry."""
    for attempt in range(1, max_retries + 1):
        try:
            Base.metadata.create_all(bind=engine)
            _ensure_jobs_columns()
            return
        except Exception as e:
            if attempt == max_retries:
                logger.error(f"Failed to initialize database after {max_retries} attempts: {e}")
                raise
            logger.warning(
                f"Database connection not ready on attempt {attempt}/{max_retries} ({e}). Retrying in {retry_delay}s..."
            )
            time.sleep(retry_delay)


@contextmanager
def get_db() -> Iterator[Session]:
    """Context manager yielding a transactional database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def reconcile_stale_local_jobs(now: float | None = None) -> list[str]:
    """Mark orphaned pending or running local jobs as failed after an unclean shutdown."""
    ts = time.time() if now is None else now
    reconciled: list[str] = []
    with get_db() as db:
        stale = db.query(JobModel).filter(JobModel.status.in_(["pending", "running"])).all()
        if not stale:
            return reconciled
        for job in stale:
            job.status = "failed"
            job.exit_code = -1
            if job.finished_at is None:
                job.finished_at = ts
            if not job.error_message:
                job.error_message = "Job interrupted by process shutdown or restart."
            reconciled.append(job.id)
        db.commit()
    return reconciled
