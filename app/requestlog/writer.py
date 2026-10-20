import asyncio
import contextlib
import logging

from app.requestlog.store import RequestEntry, RequestLogStore

log = logging.getLogger(__name__)

MAX_BATCH = 100


class AsyncRequestLogger:
    """Takes entries from requests and writes them to the store in the background.

    `record()` never waits and never raises, so logging adds no latency to a request and a
    database problem cannot fail one. If the queue is full (database badly behind) the entry is
    dropped and a warning is logged: losing a log row is better than slowing the gateway.
    """

    def __init__(self, store: RequestLogStore, max_queue: int = 10_000):
        self._store = store
        self._queue: asyncio.Queue[RequestEntry] = asyncio.Queue(maxsize=max_queue)
        self._worker: asyncio.Task | None = None

    def record(self, entry: RequestEntry) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.get_running_loop().create_task(self._run())
        try:
            self._queue.put_nowait(entry)
        except asyncio.QueueFull:
            log.warning("request log queue full; dropping an entry")

    async def flush(self) -> None:
        """Wait until everything recorded so far has been written (or failed)."""
        await self._queue.join()

    async def close(self) -> None:
        await self.flush()
        if self._worker:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker

    async def _run(self) -> None:
        while True:
            batch = [await self._queue.get()]
            while len(batch) < MAX_BATCH and not self._queue.empty():
                batch.append(self._queue.get_nowait())
            try:
                await self._store.add_many(batch)
            except Exception:
                log.exception("could not write %d request log rows", len(batch))
            finally:
                for _ in batch:
                    self._queue.task_done()
