"""SYNC_INTERVAL caps the sync worker's idle wait: each wait is
``min(backoff step, SYNC_INTERVAL)``, read from the live settings on every
sleep."""
from __future__ import annotations

import asyncio
import types
from unittest.mock import MagicMock

from web.services import sync_worker as sw_mod
from web.services.sync_worker import BACKOFF_STEPS, SyncWorker


class _Provider:
    def __init__(self, interval):
        self.snap = types.SimpleNamespace(sync_interval_seconds=interval)

    def get(self):
        return self.snap


def _make_worker(provider):
    sw = SyncWorker.__new__(SyncWorker)
    sw._provider = provider
    sw._stop = asyncio.Event()
    sw._kick = asyncio.Event()
    sw._backoff_idx = 0
    return sw


async def _run_recording_waits(sw, monkeypatch, n, cycle, between=None):
    """Run ``_run`` without really sleeping and return the first ``n``
    sleep timeouts. ``between(i)`` runs after the i-th is recorded."""
    waits: list[float] = []

    async def fake_wait_for(aw, timeout):
        waits.append(timeout)
        if between is not None:
            between(len(waits) - 1)
        if len(waits) >= n:
            sw._stop.set()
        aw.close()  # the un-awaited _kick.wait() coroutine
        raise TimeoutError

    sw._cycle = cycle
    monkeypatch.setattr(sw_mod.asyncio, "wait_for", fake_wait_for)
    await sw._run()
    monkeypatch.undo()
    return waits


async def _idle():
    return False


async def _record_waits(sw, monkeypatch, n, between=None):
    return await _run_recording_waits(sw, monkeypatch, n, _idle, between)


async def test_interval_caps_backoff_steps(monkeypatch):
    sw = _make_worker(_Provider(60))
    waits = await _record_waits(sw, monkeypatch, 6)
    assert waits == [10, 30, 60, 60, 60, 60]


async def test_steps_below_interval_unchanged_at_default(monkeypatch):
    sw = _make_worker(_Provider(600))
    waits = await _record_waits(sw, monkeypatch, 5)
    assert waits == [10, 30, 120, 600, 600]
    assert BACKOFF_STEPS[-1] == 600


async def test_interval_above_top_step_does_not_stretch_wait(monkeypatch):
    sw = _make_worker(_Provider(3600))
    waits = await _record_waits(sw, monkeypatch, 5)
    assert waits == [10, 30, 120, 600, 600]


async def test_changed_interval_applies_on_next_sleep(monkeypatch):
    provider = _Provider(600)
    sw = _make_worker(provider)

    def between(i):
        if i == 3:  # after the first 600 s sleep, the user lowers it
            provider.snap = types.SimpleNamespace(sync_interval_seconds=90)

    waits = await _record_waits(sw, monkeypatch, 6, between=between)
    assert waits == [10, 30, 120, 600, 90, 90]


async def test_work_done_still_rechecks_after_one_second(monkeypatch):
    sw = _make_worker(_Provider(60))
    results = iter([True, False])

    async def cycle():
        return next(results, False)

    waits = await _run_recording_waits(sw, monkeypatch, 2, cycle)
    assert waits == [1.0, 10]


# ---- settings change wakes a running worker ----

def _snap(addr="1.2.3.4", enabled=True):
    s = MagicMock()
    s.address = addr
    s.enable_scheduled_sync = enabled
    return s


def test_sync_interval_change_kicks_worker():
    from web.app import _sync_worker_action

    assert _sync_worker_action({"SYNC_INTERVAL"}, _snap()) == "kick"
    # Start/stop keys take precedence over a kick.
    assert _sync_worker_action(
        {"SYNC_INTERVAL", "ENABLE_SCHEDULED_SYNC"}, _snap(enabled=False)
    ) == "stop"
    assert _sync_worker_action(
        {"SYNC_INTERVAL", "ADDRESS"}, _snap()
    ) == "start"
