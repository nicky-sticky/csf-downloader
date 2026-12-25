from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class JobSubmissionResult:
    """Structured result returned by executor job submission."""

    job: dict[str, Any]
    outcome: str  # "started" | "queued" | "coalesced"


class IJobExecutor(ABC):
    """Abstract base executor interface enforcing unified job management methods."""

    @abstractmethod
    async def submit_job(
        self,
        job_id: str,
        command: str,
        category: str,
        targets: dict[str, Any] | None = None,
        *,
        conflict_policy: str | None = None,
        idempotency_key: str | None = None,
    ) -> JobSubmissionResult:
        """Schedule a registered task through the category scheduler and execute/queue it."""
        pass

    @abstractmethod
    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a running or pending job."""
        pass

    @abstractmethod
    async def send_input(self, job_id: str, data: str) -> bool:
        """Inject interactive user input into the task stdio."""
        pass

    @abstractmethod
    async def stream_output(
        self,
        job_id: str,
        after: str | int | None = None,
        *,
        include_heartbeat: bool = False,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream cursor-resumable telemetry frames line-by-line for a specific task."""
        pass

    @abstractmethod
    async def get_status(self, job_id: str) -> dict[str, Any] | None:
        """Query metadata and state of the execution record."""
        pass

    @abstractmethod
    def get_job(self, job_id: str) -> dict[str, Any] | None:
        """Fetch a single job record by ID."""
        pass

    @abstractmethod
    def query_jobs(
        self,
        *,
        status: str | None = None,
        category: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """List filtered job records newest-first alongside the total matching count."""
        pass

    @abstractmethod
    def delete_job(self, job_id: str) -> str:
        """Delete a single terminal job record and return 'deleted', 'not_found', or 'active'."""
        pass

    @abstractmethod
    def clear_jobs(self, only_completed: bool = False) -> None:
        """Delete job history records from the database."""
        pass

    @abstractmethod
    def reconcile_stale_jobs(self) -> list[str]:
        """Reconcile orphaned jobs on startup or poll."""
        pass
