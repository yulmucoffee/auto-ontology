# SPDX-License-Identifier: Apache-2.0

"""``_stream_slot`` sends an event when it arrives, not at the next poll."""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any

import pytest

from auto_ontology.server.chat import router

_PING = ": ping\n\n"
_DONE = "data: [DONE]\n\n"
#: Far longer than a test may take: a consumer that slept through its wait
#: instead of being woken fails on time, not by luck.
_NEVER_S = 30.0
_PROMPT_S = 5.0


def _slot() -> router._Slot:
    return router._Slot(
        key=f"user:{uuid.uuid4()}",
        worker=None,  # type: ignore[arg-type]
        user_id="user",
        conversation_id=uuid.uuid4(),
        analytics_id="analytics",
        question="how many orders?",
        client_alive=threading.Event(),
        cancelled=threading.Event(),
        released=threading.Event(),
    )


def _later(function: Any, *args: Any) -> None:
    threading.Timer(0.05, function, args=args).start()


def test_a_finished_run_is_replayed_whole() -> None:
    slot = _slot()
    router._append(slot, {"type": "step", "node": "retrieve"})
    router._append(slot, {"type": "result", "answer": {"response": "42"}})
    router._finish(slot)

    assert list(router._stream_slot(slot)) == [
        router._sse({"type": "step", "node": "retrieve"}),
        router._sse({"type": "result", "answer": {"response": "42"}}),
        _DONE,
    ]


def test_a_waiting_consumer_is_woken_by_the_next_event_and_by_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(router, "_BUFFER_POLL_S", _NEVER_S)
    slot = _slot()
    stream = router._stream_slot(slot)

    started = time.monotonic()
    _later(router._append, slot, {"type": "step", "node": "run_sql"})
    assert next(stream) == router._sse({"type": "step", "node": "run_sql"})
    _later(router._finish, slot)
    assert next(stream) == _DONE

    assert time.monotonic() - started < _PROMPT_S


def test_a_quiet_run_still_gets_heartbeats(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router, "_BUFFER_POLL_S", 0.01)
    slot = _slot()
    stream = router._stream_slot(slot)

    assert [next(stream) for _ in range(3)] == [_PING, _PING, _PING]


def test_a_heartbeat_follows_quiet_not_an_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One after every event would double what a busy run writes."""
    monkeypatch.setattr(router, "_BUFFER_POLL_S", _NEVER_S)
    slot = _slot()
    router._append(slot, {"type": "step", "node": "retrieve"})
    stream = router._stream_slot(slot)
    assert next(stream) == router._sse({"type": "step", "node": "retrieve"})

    _later(router._append, slot, {"type": "step", "node": "run_sql"})

    assert next(stream) == router._sse({"type": "step", "node": "run_sql"})


def test_two_consumers_each_see_every_event(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router, "_BUFFER_POLL_S", _NEVER_S)
    slot = _slot()
    router._append(slot, {"type": "step", "node": "retrieve"})
    seen: list[list[str]] = [[], []]

    def watch(index: int) -> None:
        seen[index] = [chunk for chunk in router._stream_slot(slot) if chunk != _PING]

    watchers = [threading.Thread(target=watch, args=(n,)) for n in range(2)]
    for watcher in watchers:
        watcher.start()
    router._append(slot, {"type": "result", "answer": {"response": "42"}})
    router._finish(slot)
    for watcher in watchers:
        watcher.join(_PROMPT_S)

    expected = [
        router._sse({"type": "step", "node": "retrieve"}),
        router._sse({"type": "result", "answer": {"response": "42"}}),
        _DONE,
    ]
    assert seen == [expected, expected]
