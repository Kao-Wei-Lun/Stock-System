"""Bounded I/O lanes: a stalled SDK must not starve local page reads.

Cancellation cannot stop a native call. Keep its physical slot until completion;
history callers additionally retain StockCandleBudget's existing shield/lock.
"""
import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from time import monotonic
from weakref import WeakKeyDictionary


class IOAdmissionTimeout(TimeoutError):
    """The work was never admitted to its worker pool."""


class IOLane:
    def __init__(self, name, workers=2, queue_limit=4, admission_timeout=5):
        self.name, self.workers = name, workers
        self.queue_limit, self.admission_timeout = queue_limit, admission_timeout
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='qv-'+name)
        self.slots = WeakKeyDictionary()
        self.active = self.waiting = self.rejected = self.completed = 0
        self.last_wait_seconds = self.last_execution_seconds = 0.0

    async def run(self, function, *args, **kwargs):
        loop = asyncio.get_running_loop()
        semaphore = self.slots.setdefault(loop, asyncio.Semaphore(self.workers))
        # A burst can reach admission before semaphore.acquire() gets a turn.
        # Count worker slots as well, so idle capacity isn't rejected as queued.
        if self.active + self.waiting >= self.workers + self.queue_limit:
            self.rejected += 1
            raise IOAdmissionTimeout(self.name + ' queue is full')
        queued = monotonic()
        self.waiting += 1
        try:
            await asyncio.wait_for(semaphore.acquire(), self.admission_timeout)
        except TimeoutError as exc:
            self.rejected += 1
            raise IOAdmissionTimeout(self.name + ' admission timed out') from exc
        finally:
            self.waiting -= 1
        self.last_wait_seconds = monotonic() - queued
        self.active += 1
        started = monotonic()
        context = contextvars.copy_context()
        try:
            future = loop.run_in_executor(self.executor, context.run, partial(function, *args, **kwargs))
        except BaseException:
            self.active -= 1
            semaphore.release()
            raise

        def completed(done):
            self.active -= 1
            self.completed += 1
            self.last_execution_seconds = monotonic() - started
            semaphore.release()
            if not done.cancelled():
                done.exception()  # Consume exceptions even after caller cancellation.
        future.add_done_callback(completed)
        return await asyncio.shield(future)

    def status(self):
        return {k: getattr(self, k) for k in ('workers', 'active', 'waiting', 'rejected',
                'completed', 'last_wait_seconds', 'last_execution_seconds')}


lanes = {name: IOLane(name, workers) for name, workers in
         [('market-rest', 4), ('market-connect', 2), ('news-read', 2),
          ('news-write', 1), ('news-enrich', 1), ('official-data', 2), ('calendar', 1),
          ('minute-storage', 1), ('macro-read', 1),
          ('flow-read', 2), ('flow-history', 2), ('flow-storage', 1), ('flow-write', 1),
          ('flow-capture', 1), ('flow-research', 1), ('flow-pressure-review', 1), ('flow-stream', 1),
          ('report-research', 1), ('evidence-backup', 1)]}
# Stock and ETF summaries may arrive together. Their cold reads can exceed
# the interactive archive lane's admission limit, even for a valid archive.
lanes['flow-daily-review'] = IOLane('flow-daily-review', workers=1, queue_limit=2, admission_timeout=24)


async def run_io(lane, function, *args, **kwargs):
    return await lanes[lane].run(function, *args, **kwargs)


def metrics():
    return {name: lane.status() for name, lane in lanes.items()}
