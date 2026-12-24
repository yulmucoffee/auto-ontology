# SPDX-FileCopyrightText: Copyright (c) 2024-2026, NVIDIA CORPORATION & AFFILIATES.
# All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Tests for the prewarmed chat worker's request loop."""

import threading
import time
from typing import Any

from pytest import LogCaptureFixture, MonkeyPatch, raises

from auto_ontology.server.chat import worker as worker_module


class _FakeQueue:
    """Queue stub: yields queued messages, then ends the loop like a closed pipe."""

    def __init__(self, items: list[Any] | None = None) -> None:
        self._items = list(items or [])
        self.puts: list[Any] = []

    def get(self) -> Any:
        if self._items:
            return self._items.pop(0)
        # The real loop returns when the pipe closes; this ends the test cleanly.
        raise EOFError

    def put(self, item: Any) -> None:
        self.puts.append(item)


def _run_loop(
    monkeypatch: MonkeyPatch,
    connector_batches: list[list[str]],
    *,
    evidence: str | None = None,
    user_id: str | None = "u1",
) -> dict:
    """Drive one ASK through ``_worker_loop`` and return the agent payload it built.

    ``connector_batches`` is what successive ``get_connectors()`` calls return, so a
    worker that booted before the store was reachable can be simulated with ``[[], [...]]``.
    """
    # Importing the agent module builds LLM clients at import time and lets an
    # EnvironmentError escape when no key is configured. Stub the factories before that
    # import is triggered below; the clients are never used, since stream_agent_response
    # is replaced too. (Patching the env instead is not enough — model config resolution
    # is cached, so an earlier import in the same session wins.)
    monkeypatch.setattr(
        "auto_ontology.utils.llm_invoke.get_llm_client", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "auto_ontology.utils.llm_invoke.get_non_reasoning_llm_client",
        lambda *a, **k: None,
    )

    remaining = list(connector_batches)

    def fake_get_connectors() -> list[str]:
        return remaining.pop(0) if remaining else []

    captured: dict = {}

    def fake_stream(payload: dict) -> Any:
        captured.update(payload)
        return iter(())

    monkeypatch.setattr("auto_ontology.connectors.get_connectors", fake_get_connectors)
    monkeypatch.setattr(
        "auto_ontology.utils.get_data_objects_retriever", lambda: "data"
    )
    monkeypatch.setattr(
        "auto_ontology.utils.get_semantic_objects_retriever", lambda: "semantic"
    )
    monkeypatch.setattr(
        "auto_ontology.server.chat.settings_dal.fetch_acronyms", lambda: []
    )
    monkeypatch.setattr(
        "auto_ontology.server.chat.settings_dal.fetch_custom_prompts", lambda: ""
    )
    monkeypatch.setattr(
        "auto_ontology.retrieval.text_to_sql.main.stream_agent_response", fake_stream
    )

    in_q = _FakeQueue(
        [(worker_module._MSG_ASK, ("q", None, None, None, [], evidence, user_id))]
    )
    worker_module._worker_loop(in_q, _FakeQueue())
    return captured


def test_worker_reresolves_connectors_before_building_the_payload(
    monkeypatch: MonkeyPatch,
) -> None:
    """A worker that booted with no connections must heal on the next question.

    Regression: the payload was built from a reference captured *before* the lazy
    re-resolve, so rebinding the local did not reach it and every question kept
    failing with "missing required 'connectors'" until the pod restarted.
    """
    payload = _run_loop(monkeypatch, connector_batches=[[], ["healed-connector"]])

    assert payload["connectors"] == ["healed-connector"]


def test_worker_reuses_the_boot_connectors_when_they_are_present(
    monkeypatch: MonkeyPatch,
) -> None:
    """The healthy path must not re-resolve — that would query the store per question."""
    payload = _run_loop(monkeypatch, connector_batches=[["boot-connector"]])

    assert payload["connectors"] == ["boot-connector"]
    assert payload["question"] == "q"
    assert payload["evidence"] == ""


def test_a_flag_read_that_fails_answers_without_conversation_memory(
    monkeypatch: MonkeyPatch,
) -> None:
    def unreadable(_key: str) -> bool:
        raise ConnectionError("store unreachable")

    monkeypatch.setattr("auto_ontology.infra.feature_flags.is_flag_enabled", unreadable)

    payload = _run_loop(monkeypatch, connector_batches=[["boot-connector"]])

    assert payload["question"] == "q"
    assert "conversation" not in payload


def test_the_conversation_flag_turns_conversation_memory_on(
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "auto_ontology.infra.feature_flags.is_flag_enabled", lambda _key: True
    )

    payload = _run_loop(monkeypatch, connector_batches=[["boot-connector"]])

    assert payload["conversation"] is True
    assert payload["user_id"] == "u1"


def test_a_question_with_no_user_is_answered_without_conversation_memory(
    monkeypatch: MonkeyPatch,
) -> None:
    """Memory is read as the asking user's; with no one asking, there is none."""
    monkeypatch.setattr(
        "auto_ontology.infra.feature_flags.is_flag_enabled", lambda _key: True
    )

    payload = _run_loop(
        monkeypatch, connector_batches=[["boot-connector"]], user_id=None
    )

    assert "conversation" not in payload
    assert "user_id" not in payload


def test_worker_forwards_evidence_without_changing_question(
    monkeypatch: MonkeyPatch,
) -> None:
    payload = _run_loop(
        monkeypatch,
        connector_batches=[["boot-connector"]],
        evidence="status means accounts.status",
    )

    assert payload["question"] == "q"
    assert payload["processing_question"] == "q"
    assert payload["evidence"] == "status means accounts.status"


class _FakeProc:
    """Process stub whose liveness and exit code the test controls."""

    def __init__(self, alive: bool, exitcode: int | None = None) -> None:
        self.alive = alive
        self.exitcode = exitcode

    def is_alive(self) -> bool:
        return self.alive

    def terminate(self) -> None:
        self.alive = False

    def kill(self) -> None:
        self.alive = False

    def join(self, timeout: float | None = None) -> None:
        pass


class _FakeOutQueue:
    """Outbound queue stub with the timeout semantics ``drain_until_ready`` uses."""

    def __init__(self, items: list[Any] | None = None) -> None:
        self._items = list(items or [])

    def get(self, timeout: float | None = None) -> Any:
        if self._items:
            return self._items.pop(0)
        raise worker_module.Empty

    def get_nowait(self) -> Any:
        return self.get(timeout=0)


# Captured before tests swap ``worker_module.PrewarmedWorker`` for a factory.
_PrewarmedWorker = worker_module.PrewarmedWorker


def _fake_worker(
    proc: _FakeProc, out_items: list[Any] | None = None
) -> "worker_module.PrewarmedWorker":
    """A ``PrewarmedWorker`` wired to stubs instead of a real subprocess."""
    worker = _PrewarmedWorker.__new__(_PrewarmedWorker)
    worker._proc = proc  # type: ignore[assignment]
    worker._out_q = _FakeOutQueue(out_items)  # type: ignore[assignment]
    worker._in_q = _FakeQueue()  # type: ignore[assignment]
    worker._startup_error = None
    return worker


def test_drain_returns_when_the_worker_exits_before_ready() -> None:
    """Regression: a child that died during startup left the wait blocked forever."""
    worker = _fake_worker(_FakeProc(alive=False, exitcode=1))

    assert worker.drain_until_ready() is False
    assert worker.startup_error == "worker exited during startup (exit code 1)"


def test_drain_reads_an_error_queued_just_before_the_worker_exited() -> None:
    """The child's init-error message must win over the bare exit code."""
    proc = _FakeProc(alive=False, exitcode=0)
    worker = _fake_worker(proc)
    queue = worker._out_q
    gets = iter([worker_module.Empty, (worker_module._TAG_ERROR, "boom")])

    def get(timeout: float | None = None) -> Any:
        item = next(gets)
        if item is worker_module.Empty:
            raise worker_module.Empty
        return item

    queue.get = get  # type: ignore[method-assign]
    queue.get_nowait = lambda: get(0)  # type: ignore[method-assign]

    assert worker.drain_until_ready() is False
    assert worker.startup_error == "boom"


def test_drain_records_a_reported_init_error() -> None:
    worker = _fake_worker(
        _FakeProc(alive=True),
        [
            (worker_module._TAG_ERROR, "Worker init failed: no model"),
            (worker_module._TAG_DONE, None),
        ],
    )

    assert worker.drain_until_ready() is False
    assert worker.startup_error == "Worker init failed: no model"


def test_drain_returns_true_on_ready() -> None:
    worker = _fake_worker(_FakeProc(alive=True), [(worker_module._TAG_READY, None)])

    assert worker.drain_until_ready() is True
    assert worker.startup_error is None


def test_drain_times_out_while_the_worker_is_still_warming() -> None:
    worker = _fake_worker(_FakeProc(alive=True))

    assert worker.drain_until_ready(timeout=0.01) is False
    assert worker.startup_error is None


def test_submit_queues_nothing_after_a_failed_startup() -> None:
    """No child reads the input pipe, so a large payload could block the feeder."""
    worker = _fake_worker(_FakeProc(alive=False, exitcode=1))
    worker.drain_until_ready()

    worker.submit("q", evidence="x" * 1_000_000)

    assert worker._in_q.puts == []


def test_submit_carries_who_is_asking() -> None:
    worker = _fake_worker(_FakeProc(alive=True))

    worker.submit("q", user_id="u1")

    [(kind, ask)] = worker._in_q.puts
    assert kind == worker_module._MSG_ASK
    assert ask[-1] == "u1"


def test_events_raise_the_startup_error_instead_of_waiting() -> None:
    worker = _fake_worker(_FakeProc(alive=False, exitcode=1))
    worker.drain_until_ready()

    try:
        next(worker.events())
    except RuntimeError as exc:
        assert str(exc) == (
            "chat worker failed to start: worker exited during startup (exit code 1)"
        )
    else:
        raise AssertionError("events() should raise the startup error")


def test_a_failed_question_leaves_nothing_for_the_next_one() -> None:
    """Regression: raising on the error left the child's ``done`` queued, so the
    next question on the reused worker ended at once and every later one got
    the answer to the question before it."""
    worker = _fake_worker(
        _FakeProc(alive=True),
        [
            (worker_module._TAG_EVENT, {"type": "step", "node": "first"}),
            (worker_module._TAG_ERROR, "boom"),
            (worker_module._TAG_DONE, None),
            (worker_module._TAG_EVENT, {"type": "result", "answer": "second"}),
            (worker_module._TAG_DONE, None),
        ],
    )

    first: list[Any] = []
    with raises(RuntimeError, match="boom"):
        for event in worker.events():
            first.append(event)

    assert first == [{"type": "step", "node": "first"}]
    assert list(worker.events()) == [{"type": "result", "answer": "second"}]


def test_an_error_still_raises_when_the_worker_dies_before_done() -> None:
    worker = _fake_worker(
        _FakeProc(alive=False, exitcode=1), [(worker_module._TAG_ERROR, "boom")]
    )

    with raises(RuntimeError, match="boom"):
        list(worker.events())


def test_acquire_cold_start_fails_fast_when_the_worker_dies(
    monkeypatch: MonkeyPatch,
) -> None:
    """``acquire()`` must hand back a worker whose events report the failure."""
    monkeypatch.setattr(worker_module.WarmPool, "_spawn_async", lambda self, gen: None)
    monkeypatch.setattr(
        worker_module,
        "PrewarmedWorker",
        lambda: _fake_worker(_FakeProc(alive=False, exitcode=1)),
    )
    pool = worker_module.WarmPool()

    worker = pool.acquire()

    assert worker.startup_error is not None
    assert not worker.is_alive()


def test_standby_that_fails_to_start_is_not_kept(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(worker_module.WarmPool, "_spawn_async", lambda self, gen: None)
    monkeypatch.setattr(
        worker_module,
        "PrewarmedWorker",
        lambda: _fake_worker(_FakeProc(alive=False, exitcode=1)),
    )
    pool = worker_module.WarmPool(size=1)

    pool._spawn_sync(0)

    assert pool._idle == []
    assert pool._spawning == 0


def _ready_worker() -> "worker_module.PrewarmedWorker":
    return _fake_worker(_FakeProc(alive=True), [(worker_module._TAG_READY, None)])


class _Spawns:
    """Records the pool's background spawns and runs them when a test says so."""

    def __init__(self, monkeypatch: MonkeyPatch) -> None:
        self.pending: list[tuple[worker_module.WarmPool, int]] = []
        self.started: list[worker_module.PrewarmedWorker] = []
        monkeypatch.setattr(
            worker_module.WarmPool,
            "_spawn_async",
            lambda pool, generation: self.pending.append((pool, generation)),
        )
        monkeypatch.setattr(worker_module, "PrewarmedWorker", self._start)
        # On the caller's thread, so a test can look at the worker right away.
        monkeypatch.setattr(
            worker_module.WarmPool, "_discard", lambda pool, worker: worker.kill()
        )

    def _start(self) -> "worker_module.PrewarmedWorker":
        self.started.append(_ready_worker())
        return self.started[-1]

    def finish(self) -> None:
        """Let every spawn asked for so far become ready."""
        pending, self.pending = self.pending, []
        for pool, generation in pending:
            pool._spawn_sync(generation)


def test_the_pool_warms_as_many_workers_as_its_size(monkeypatch: MonkeyPatch) -> None:
    spawns = _Spawns(monkeypatch)
    pool = worker_module.WarmPool(size=3)
    spawns.finish()

    assert len(spawns.started) == 3
    assert pool._idle == spawns.started


def test_questions_asked_together_each_get_a_warm_worker(
    monkeypatch: MonkeyPatch,
) -> None:
    spawns = _Spawns(monkeypatch)
    pool = worker_module.WarmPool(size=2)
    spawns.finish()

    first, second = pool.acquire(), pool.acquire()

    assert {id(first), id(second)} == {id(w) for w in spawns.started}
    # Neither was cold-started, and taking them asked for no replacement.
    assert len(spawns.started) == 2
    assert spawns.pending == []


def test_returned_workers_are_kept_up_to_the_pool_size(
    monkeypatch: MonkeyPatch,
) -> None:
    spawns = _Spawns(monkeypatch)
    pool = worker_module.WarmPool(size=2)
    spawns.finish()
    first, second, third = pool.acquire(), pool.acquire(), pool.acquire()
    assert len(spawns.started) == 3  # the third was started on demand

    for worker in (first, second, third):
        pool.return_alive(worker)

    assert pool._idle == [first, second]
    assert not third.is_alive()
    assert spawns.pending == []


def test_a_dead_idle_worker_is_passed_over(monkeypatch: MonkeyPatch) -> None:
    spawns = _Spawns(monkeypatch)
    pool = worker_module.WarmPool(size=2)
    spawns.finish()
    alive, dead = spawns.started
    dead.kill()

    assert pool.acquire() is alive


def test_a_cancelled_worker_is_replaced_only_when_the_pool_is_short(
    monkeypatch: MonkeyPatch,
) -> None:
    spawns = _Spawns(monkeypatch)
    pool = worker_module.WarmPool(size=1)
    spawns.finish()
    on_demand = _ready_worker()

    pool.replace(on_demand)
    assert spawns.pending == []

    held = pool.acquire()
    pool.replace(held)

    assert not held.is_alive() and not on_demand.is_alive()
    assert len(spawns.pending) == 1
    # A second cancel while that one is still starting asks for no other.
    pool.replace(_ready_worker())
    assert len(spawns.pending) == 1


def test_one_cancel_starts_one_worker_while_the_others_are_busy(
    monkeypatch: MonkeyPatch,
) -> None:
    spawns = _Spawns(monkeypatch)
    pool = worker_module.WarmPool(size=3)
    spawns.finish()
    cancelled, busy, also_busy = pool.acquire(), pool.acquire(), pool.acquire()

    pool.replace(cancelled)

    # One for the worker that was killed; the two still busy come back.
    assert len(spawns.pending) == 1
    spawns.finish()
    pool.return_alive(busy)
    pool.return_alive(also_busy)
    assert len(pool._idle) == 3
    assert busy.is_alive() and also_busy.is_alive()


def test_a_refresh_drops_every_worker_started_before_it(
    monkeypatch: MonkeyPatch,
) -> None:
    spawns = _Spawns(monkeypatch)
    pool = worker_module.WarmPool(size=2)
    spawns.finish()
    busy = pool.acquire()
    (idle,) = pool._idle
    # One more has been asked for, and not started, when the connections change.
    pool.replace(_ready_worker())
    assert len(spawns.pending) == 1

    pool.refresh()
    spawns.finish()

    assert not idle.is_alive()
    fresh = pool._idle
    assert len(fresh) == 2 and all(w.generation == 1 for w in fresh)
    # The one asked for before the refresh was never started.
    assert len(spawns.started) == 4

    # The busy worker still holds the old connections: it is not taken back.
    pool.return_alive(busy)
    assert not busy.is_alive()
    assert pool._idle == fresh


def test_a_refresh_stops_a_worker_that_is_still_starting(
    monkeypatch: MonkeyPatch, caplog: LogCaptureFixture
) -> None:
    """Left to finish, a quick run of refreshes has them all starting at once."""
    monkeypatch.setattr(worker_module, "_QUEUE_POLL_S", 0.01)
    importing = _fake_worker(_FakeProc(alive=True))  # up, and never ready
    made = [importing, _ready_worker()]
    monkeypatch.setattr(worker_module, "PrewarmedWorker", lambda: made.pop(0))
    threads: list[threading.Thread] = []

    def _spawn(pool: worker_module.WarmPool, generation: int) -> None:
        threads.append(threading.Thread(target=pool._spawn_sync, args=(generation,)))
        threads[-1].start()

    monkeypatch.setattr(worker_module.WarmPool, "_spawn_async", _spawn)
    pool = worker_module.WarmPool(size=1)
    deadline = time.monotonic() + 5
    while pool._starting != [importing] and time.monotonic() < deadline:
        time.sleep(0.01)

    with caplog.at_level("ERROR", logger=worker_module.__name__):
        pool.refresh()
        # Stopped off the caller's thread, at once all the same.
        while importing.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not importing.is_alive()
        for thread in threads:
            thread.join(5)

    (fresh,) = pool._idle
    assert fresh is not importing and fresh.generation == 1
    assert pool._starting == [] and pool._spawning == 0
    # Stopped on purpose: not reported as a worker that failed to start.
    assert caplog.records == []


def test_a_surplus_worker_is_killed_without_holding_up_its_run(
    monkeypatch: MonkeyPatch,
) -> None:
    """The run is on its way to ending its stream, and a kill can take seconds."""
    monkeypatch.setattr(worker_module.WarmPool, "_spawn_async", lambda self, gen: None)
    pool = worker_module.WarmPool(size=1)
    pool._idle.append(_ready_worker())
    surplus = _ready_worker()
    dying = threading.Event()
    let_it_die = threading.Event()

    def _slow_kill() -> None:
        dying.set()
        let_it_die.wait(5)

    monkeypatch.setattr(surplus, "kill", _slow_kill)

    pool.return_alive(surplus)  # returns although the kill has not finished

    assert dying.wait(5)
    assert len(pool._idle) == 1 and surplus not in pool._idle
    let_it_die.set()


def test_shutdown_leaves_no_worker_behind(monkeypatch: MonkeyPatch) -> None:
    spawns = _Spawns(monkeypatch)
    pool = worker_module.WarmPool(size=2)
    spawns.finish()
    idle = list(pool._idle)
    pool.replace(pool.acquire())  # one more is on its way

    pool.shutdown()
    spawns.finish()

    assert pool._idle == []
    assert not any(w.is_alive() for w in idle)
    # The one on its way was not started after all.
    assert len(spawns.started) == 2


def test_warm_worker_count(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("CHAT_WORKER_START", "spawn")
    monkeypatch.delenv("CHAT_WARM_WORKERS", raising=False)
    assert worker_module.warm_worker_count() == 2
    monkeypatch.setenv("CHAT_WARM_WORKERS", "4")
    assert worker_module.warm_worker_count() == 4
    for unusable in ("0", "-1", "many", "1.5", "1000"):
        monkeypatch.setenv("CHAT_WARM_WORKERS", unusable)
        assert worker_module.warm_worker_count() == 2


def test_one_worker_waits_when_a_new_one_is_a_fork_away(
    monkeypatch: MonkeyPatch,
) -> None:
    """A forked worker is ready in a tenth of a second, so a second idle one
    would hold its memory for nothing."""
    monkeypatch.delenv("CHAT_WARM_WORKERS", raising=False)
    monkeypatch.setattr(worker_module, "worker_start_method", lambda: "forkserver")
    assert worker_module.warm_worker_count() == 1
    monkeypatch.setenv("CHAT_WARM_WORKERS", "3")
    assert worker_module.warm_worker_count() == 3
    monkeypatch.setenv("CHAT_WARM_WORKERS", "none")
    assert worker_module.warm_worker_count() == 1
