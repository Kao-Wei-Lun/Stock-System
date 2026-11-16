import asyncio
import contextvars
import threading
from concurrent.futures import ThreadPoolExecutor
import pytest
from isolated_io import IOLane


@pytest.mark.anyio
async def test_simultaneous_burst_uses_idle_workers_before_rejecting():
    lane = IOLane('test-burst', 2, queue_limit=1)
    gate = threading.Event()
    tasks = [asyncio.create_task(lane.run(gate.wait, 2)) for _ in range(3)]
    try:
        for _ in range(100):
            if lane.active == 2: break
            await asyncio.sleep(.001)
        assert lane.active == 2 and lane.waiting == 1
        with pytest.raises(TimeoutError, match='queue is full'):
            await lane.run(lambda: None)
        gate.set()
        assert await asyncio.gather(*tasks) == [True, True, True]
    finally:
        gate.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        lane.executor.shutdown()


@pytest.mark.anyio
async def test_network_stall_does_not_block_local_reads_and_context_survives():
    network = IOLane('test-network', 1)
    local = IOLane('test-local', 1)
    gate = threading.Event()
    marker = contextvars.ContextVar('caller', default='missing')
    marker.set('daily_gap_sync')
    pending = asyncio.create_task(network.run(gate.wait, 2))
    try:
        assert await asyncio.wait_for(local.run(marker.get), .5) == 'daily_gap_sync'
    finally:
        gate.set()
        await pending
        network.executor.shutdown()
        local.executor.shutdown()


@pytest.mark.anyio
async def test_cancelled_native_call_retains_slot_and_queue_is_bounded():
    lane = IOLane('test-cancel', 1, queue_limit=1, admission_timeout=.05)
    gate, started = threading.Event(), threading.Event()
    def work():
        started.set()
        gate.wait(2)
    task = asyncio.create_task(lane.run(work))
    while not started.is_set():
        await asyncio.sleep(.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert lane.active == 1
    waiter = asyncio.create_task(lane.run(lambda: None))
    await asyncio.sleep(.001)
    try:
        with pytest.raises(TimeoutError, match='queue is full'):
            await lane.run(lambda: None)
        with pytest.raises(TimeoutError):
            await waiter
        assert lane.active == 1 and lane.waiting == 0
    finally:
        gate.set()
        for _ in range(100):
            if lane.active == 0: break
            await asyncio.sleep(.005)
        lane.executor.shutdown()
    assert lane.active == 0


@pytest.mark.anyio
async def test_local_read_is_independent_of_saturated_default_executor():
    loop = asyncio.get_running_loop()
    old = loop._default_executor
    default = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(default)
    gate = threading.Event()
    blocked = loop.run_in_executor(None, gate.wait, 2)
    local = IOLane('test-default-isolation', 1)
    try:
        assert await asyncio.wait_for(local.run(lambda: 535), .5) == 535
    finally:
        gate.set()
        await blocked
        loop._default_executor = old
        default.shutdown()
        local.executor.shutdown()
