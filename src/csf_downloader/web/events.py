import asyncio
import contextlib
import json
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ServerEvent:
    """Single sequenced server event published over /api/v1/events SSE streams."""

    id: int
    event: str
    data: dict[str, Any]
    timestamp: float

    def to_sse(self) -> str:
        """Serialize event as a standard Server-Sent Events frame."""
        payload = json.dumps(self.data, separators=(",", ":"), default=str)
        return f"id: {self.id}\nevent: {self.event}\ndata: {payload}\n\n"


class EventBroker:
    """Thread-safe asyncio pub/sub broker with bounded replay history for SSE clients."""

    def __init__(self, *, history_limit: int = 256, subscriber_queue_size: int = 256) -> None:
        """Initialize monotonic sequence tracking and subscriber queues."""
        self._lock: threading.RLock = threading.RLock()
        self._history_limit = max(16, history_limit)
        self._subscriber_queue_size = max(16, subscriber_queue_size)
        self._next_id = 1
        self._history: deque[ServerEvent] = deque(maxlen=self._history_limit)
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[ServerEvent]]] = set()

    @property
    def latest_event_id(self) -> int:
        """Return the highest assigned event sequence number (or 0 if none)."""
        with self._lock:
            return self._next_id - 1

    def publish(self, event: str, data: dict[str, Any]) -> ServerEvent:
        """Record an event in replay history and notify all connected SSE subscribers."""
        now = time.time()
        with self._lock:
            entry = ServerEvent(
                id=self._next_id,
                event=event,
                data={"timestamp": now, **data},
                timestamp=now,
            )
            self._next_id += 1
            self._history.append(entry)
            subscribers_snapshot = list(self._subscribers)

        stale: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[ServerEvent]]] = []
        for loop, subscriber_queue in subscribers_snapshot:
            if loop.is_closed():
                stale.append((loop, subscriber_queue))
                continue
            try:
                loop.call_soon_threadsafe(self._enqueue_nowait, subscriber_queue, entry)
            except RuntimeError:
                stale.append((loop, subscriber_queue))

        if stale:
            with self._lock:
                for item in stale:
                    self._subscribers.discard(item)

        return entry

    @staticmethod
    def _enqueue_nowait(target: asyncio.Queue[ServerEvent], entry: ServerEvent) -> None:
        """Push an event into a subscriber queue, dropping the oldest frame if saturated."""
        if target.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                target.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            target.put_nowait(entry)

    def replay_since(self, last_event_id: int | None) -> list[ServerEvent]:
        """Return retained events strictly newer than last_event_id."""
        if last_event_id is None:
            return []
        with self._lock:
            return [item for item in self._history if item.id > last_event_id]

    async def subscribe(
        self,
        *,
        last_event_id: int | None = None,
        heartbeat_interval: float = 15.0,
    ) -> AsyncIterator[ServerEvent | None]:
        """Yield missed events from history then stream live events (None indicates keepalive heartbeat)."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[ServerEvent] = asyncio.Queue(maxsize=self._subscriber_queue_size)
        registration = (loop, queue)
        with self._lock:
            self._subscribers.add(registration)
            if last_event_id is None:
                emitted_id = self._next_id - 1
                missed_events: list[ServerEvent] = []
            else:
                emitted_id = last_event_id
                missed_events = [item for item in self._history if item.id > last_event_id]

        try:
            for missed in missed_events:
                emitted_id = max(emitted_id, missed.id)
                yield missed

            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=heartbeat_interval)
                except TimeoutError:
                    yield None
                    continue
                if event.id <= emitted_id:
                    continue
                emitted_id = event.id
                yield event
        finally:
            with self._lock:
                self._subscribers.discard(registration)

    def reset(self) -> None:
        """Clear retained history and disconnect subscribers (intended for test isolation)."""
        with self._lock:
            self._next_id = 1
            self._history.clear()
            self._subscribers.clear()


event_broker = EventBroker()
