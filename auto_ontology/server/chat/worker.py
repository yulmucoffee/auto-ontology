# SPDX-FileCopyrightText: Copyright (c) 2024-2026, NVIDIA CORPORATION & AFFILIATES.
# All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Long-lived prewarmed agent subprocesses + the warm pool that keeps them.

The agent pipeline is sync Python that spends most of its time inside
C-level calls (psycopg, httpx, embedding clients). We can't interrupt
those from another Python thread, so cancellation has to go through the
OS via process kill — same constraint as before.

What's new vs. spawn-per-request: we keep subprocesses alive between
requests. Each imports the agent and builds the retriever/connector
singletons once, then loops on an input queue: ``("ask", question)`` →
stream agent events on the output queue → idle again. The cold-start cost
is paid at server boot and at each cancel (when we kill+respawn), not per
request.

The router (see ``router.py``) allows one in-flight stream *per
conversation* rather than one globally, so any number of conversations may
run concurrently. The pool keeps ``CHAT_WARM_WORKERS`` of them warm (see
``warm_worker_count`` for the default): that many questions asked at once
each find a prewarmed worker, and any beyond that pay a cold start
(``acquire()`` starts a fresh subprocess on demand) — there is no cap on how
many can run at once, only on how many spares wait between questions.

On Linux the workers are forked from one process that has loaded the agent
(see ``worker_start_method``), so they share what it loaded instead of each
holding a copy, and a cold start is a fork and a few connections, not the
imports.
"""

from __future__ import annotations

import functools
import logging
import multiprocessing as mp
import os
import sys
import threading
import time
from queue import Empty
from typing import Any, Generator

logger = logging.getLogger(__name__)

# Wire-format tags. ``ready`` is sent once after imports + retriever/connector
# init complete, so the pool can tell a warming worker from a fully usable
# one (the parent doesn't strictly *need* to wait — submit() will just block
# on the worker's in_queue.get() until the loop runs — but knowing readiness
# helps with logging/health checks).
_TAG_READY = "ready"
_TAG_EVENT = "event"
_TAG_DONE = "done"
_TAG_ERROR = "error"

# Inbound message tags (parent → worker).
_MSG_ASK = "ask"

# How often events() polls the outbound queue. Doubles as the heartbeat
# cadence the router uses to write SSE comments.
_QUEUE_POLL_S = 0.25

# Grace window between SIGTERM and SIGKILL.
_TERMINATE_GRACE_S = 1.0

# Idle workers the pool keeps ready, when ``CHAT_WARM_WORKERS`` does not say.
#
# A question asked while every idle worker is taken waits for a new one. When
# each worker loads the agent itself (``spawn``) that is about 2.6s for the
# process and 3.4-4.3s for the question: with one idle worker, 6 to 11 of 50
# questions asked four at a time; with two, 2 or 3. So two are kept, at about
# 230 MB each that no other process shares.
#
# Forked from the process that has loaded the agent, a new worker is ready in
# about 0.1s, and none of those 50 questions took over 1s with one idle
# worker. One more would be about 60 MB once it has answered questions, for a
# few tenths of a second on a question that overlaps another. So one is kept.
_DEFAULT_WARM_WORKERS_SPAWNED = 2
_DEFAULT_WARM_WORKERS_FORKED = 1
_MAX_WARM_WORKERS = 32


def _default_warm_workers() -> int:
    if worker_start_method() == "forkserver":
        return _DEFAULT_WARM_WORKERS_FORKED
    return _DEFAULT_WARM_WORKERS_SPAWNED


def warm_worker_count() -> int:
    """``CHAT_WARM_WORKERS`` as a count, or the default when unset or unusable.

    The default is one when workers are forked and two when each is started
    with ``spawn``: see the comment on the two constants.
    """
    raw = os.environ.get("CHAT_WARM_WORKERS", "").strip()
    if not raw:
        return _default_warm_workers()
    try:
        count = int(raw)
    except ValueError:
        count = 0
    if 1 <= count <= _MAX_WARM_WORKERS:
        return count
    default = _default_warm_workers()
    logger.warning(
        "CHAT_WARM_WORKERS=%r is not a whole number from 1 to %d; keeping %d",
        raw,
        _MAX_WARM_WORKERS,
        default,
    )
    return default


#: Imported by the process the workers are forked from (see ``_context``).
_PRELOAD_MODULE = "auto_ontology.server.chat.worker_preload"

# After a worker could not be started from the fork server, how long the
# workers that follow are started with ``spawn``, as on a platform that has no
# fork server: chat has no other way to answer, and a start that fails costs
# the whole wait for it. Then the fork server is tried again, so one bad
# moment does not leave every later worker loading the agent for itself.
_FORK_SERVER_RETRY_S = 60.0
_spawn_until = 0.0  # on the clock of ``time.monotonic``


def worker_start_method() -> str:
    """How a worker process is started: ``forkserver`` or ``spawn``.

    ``forkserver`` on Linux unless ``CHAT_WORKER_START=spawn``. The agent's
    imports are about 230 MB that no process shares with another when each
    worker loads them itself. Forked from one process that has loaded them,
    the workers share those pages with it and with each other, and start
    without importing anything: measured at 0.1s to ready against about 3s.

    That process is one more to hold, so one worker takes as much this way
    as with ``spawn``. What it saves is every worker after the first, by about
    170 MB each, and the wait for one: which is why one idle worker is enough
    here (see ``warm_worker_count``).

    Linux only by default: a process that has loaded macOS system frameworks
    is not safe to fork, and Windows cannot fork.
    """
    return _start_method(
        os.environ.get("CHAT_WORKER_START", "").strip().lower(),
        sys.platform,
        "forkserver" in mp.get_all_start_methods(),
    )


@functools.lru_cache(maxsize=None)
def _start_method(wanted: str, platform: str, available: bool) -> str:
    """``worker_start_method`` for one setting, which it warns about once."""
    if wanted == "spawn":
        return "spawn"
    if wanted == "forkserver":
        if available:
            return "forkserver"
        logger.warning(
            "CHAT_WORKER_START=forkserver is not available on this platform; "
            "starting chat workers with spawn"
        )
        return "spawn"
    if wanted:
        logger.warning(
            "CHAT_WORKER_START=%r is neither forkserver nor spawn; using the default",
            wanted,
        )
    return "forkserver" if platform == "linux" and available else "spawn"


def _context() -> Any:
    """The multiprocessing context a worker and its queues are made in."""
    if worker_start_method() == "spawn" or time.monotonic() < _spawn_until:
        return mp.get_context("spawn")
    context = mp.get_context("forkserver")
    # Takes effect when the fork server starts, with the first worker. It is
    # one more process, started the way ``spawn`` starts one: single-threaded
    # and holding no connection, so forking it is safe where forking this
    # server is not.
    context.set_forkserver_preload([_PRELOAD_MODULE])
    return context


def _worker_loop(
    in_q: "mp.Queue[tuple[str, Any]]",
    out_q: "mp.Queue[tuple[str, Any]]",
) -> None:
    """Subprocess entry: import once, then process ``ask`` messages forever."""

    # `multiprocessing` with the `spawn` start method does NOT inherit the
    # parent's logging configuration — the child runs straight into this
    # function, never executing the parent's `logging.basicConfig` call in
    # `auto_ontology.server.__main__`. Without re-applying it here, INFO-level logs
    # from the agent ("Final answer (Xs):", per-step traces, etc.) are
    # silently dropped because Python's default root level is WARNING.
    # Subprocess stdout/stderr are inherited from the parent, so once
    # configured, log lines flow into the same terminal as everything else.
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        from auto_ontology.retrieval.text_to_sql.main import (
            stream_agent_response,
        )
        from auto_ontology.retrieval.text_to_sql.follow_up import resolve_follow_up

        from auto_ontology.connectors import get_connectors
        from auto_ontology.infra import feature_flags
        from auto_ontology.utils.llm_invoke import (
            get_llm_client,
            get_non_reasoning_llm_client,
        )
        from auto_ontology.utils import (
            get_data_objects_retriever,
            get_semantic_objects_retriever,
        )
        from auto_ontology.server.chat.settings_dal import (
            fetch_acronyms,
            fetch_custom_prompts,
        )

        # Eagerly build the heavyweights so they're hot before the first ask.
        data_retriever = get_data_objects_retriever()
        semantic_retriever = get_semantic_objects_retriever()
        connectors = get_connectors()
        try:
            follow_up_llm = get_non_reasoning_llm_client(max_tokens=4096)
        except Exception:
            try:
                follow_up_llm = get_llm_client(max_tokens=4096)
            except Exception:
                logger.exception(
                    "No LLM available for follow-up resolution; using raw questions"
                )
                follow_up_llm = None
    except BaseException as exc:  # noqa: BLE001 — surface init failure to parent
        logger.exception("Worker init failed")
        try:
            out_q.put((_TAG_ERROR, f"Worker init failed: {exc}"))
            out_q.put((_TAG_DONE, None))
        except Exception:  # noqa: BLE001
            pass
        return

    try:
        out_q.put((_TAG_READY, None))
    except Exception:  # noqa: BLE001
        return

    while True:
        try:
            message = in_q.get()
        except (EOFError, OSError):
            return
        if not isinstance(message, tuple) or len(message) != 2:
            continue
        tag, payload = message
        if tag != _MSG_ASK:
            continue

        (
            question,
            prediction,
            target_db,
            subject_token,
            conversation_history,
            evidence,
            user_id,
        ) = payload
        try:
            # Connections are resolved once at worker init. If that
            # lookup came back empty — the store not yet reachable when this
            # subprocess booted, or the first connection created afterwards —
            # the snapshot would stay empty for the life of the process and
            # every question would fail with "missing required 'connectors'"
            # until the pod restarted. Re-resolve lazily so the worker heals
            # itself; get_connectors() caches a non-empty result and only
            # retries while there is nothing to cache, so this costs nothing
            # on the normal path.
            #
            # This has to run BEFORE ``ask_connectors`` is bound: binding first
            # would capture the stale empty list, and rebinding ``connectors``
            # here would not update it, leaving the healing ineffective.
            if not connectors:
                connectors = get_connectors()

            # Per-user Databricks auth trades the prewarmed connectors for ones
            # bound to the caller's exchanged token. Databricks connectors open
            # connections per operation, so rebuilding them here is cheap.
            if subject_token is not None:
                from auto_ontology.connectors.registry import (
                    get_connectors_for_subject_token,
                )

                ask_connectors = get_connectors_for_subject_token(subject_token)
            else:
                ask_connectors = connectors

            is_follow_up, processing_question = resolve_follow_up(
                question=question,
                history=conversation_history,
                llm=follow_up_llm,
            )
            logger.info(
                "Conversation context resolution: follow_up=%s processing_question=%s",
                is_follow_up,
                processing_question,
            )
            custom_prompts = fetch_custom_prompts()

            agent_payload = {
                "question": question,
                "evidence": evidence or "",
                "processing_question": processing_question,
                "prediction": prediction,
                "data_retriever": data_retriever,
                "semantic_retriever": semantic_retriever,
                "connectors": ask_connectors,
                "acronyms": fetch_acronyms(),
                "custom_prompts": custom_prompts,
            }
            if target_db:
                agent_payload["target_db"] = target_db
            # Scoped to target_db when the agent starts with one, across every
            # memory when it does not, and to the asking user's transcripts
            # either way: a question with no user is answered without memory.
            try:
                conversation = user_id is not None and feature_flags.is_flag_enabled(
                    feature_flags.CONVERSATION_ENABLED_KEY
                )
            except Exception:  # noqa: BLE001 — answer without memory instead
                logger.warning(
                    "Could not read the conversation flag; answering without "
                    "conversation memory",
                    exc_info=True,
                )
                conversation = False
            if conversation:
                agent_payload["conversation"] = True
                agent_payload["user_id"] = user_id
            for event in stream_agent_response(agent_payload):
                out_q.put((_TAG_EVENT, event))
        except BaseException as exc:  # noqa: BLE001 — surface to parent
            logger.exception("Agent run failed")
            try:
                out_q.put((_TAG_ERROR, str(exc)))
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                out_q.put((_TAG_DONE, None))
            except Exception:  # noqa: BLE001
                pass


class PrewarmedWorker:
    """A subprocess running ``_worker_loop`` — imports done, ready to ask.

    Lifecycle:

        worker = PrewarmedWorker()  # spawns subprocess; returns immediately
        worker.submit(question)     # enqueue question
        for event in worker.events():  # iterate until DONE / proc death
            ...
        # Optionally reuse: worker is now idle, can take another submit().
        worker.kill()               # SIGTERM → SIGKILL; idempotent
    """

    #: Which refresh of its pool the worker was started under; the pool sets
    #: it, and takes back no worker started before its latest refresh.
    generation: int = 0

    def __init__(self) -> None:
        # Set by ``drain_until_ready`` when the subprocess reports an init
        # error or exits before sending READY; ``events()`` raises it.
        self._startup_error: str | None = None
        context = _context()
        self._make(context)
        try:
            self._proc.start()
        except (OSError, EOFError):
            if context.get_start_method() != "forkserver":
                raise
            # No fork server to start from: it could not be started (no
            # writable temporary directory for its socket, say) or it died
            # with this request in hand.
            global _spawn_until
            _spawn_until = time.monotonic() + _FORK_SERVER_RETRY_S
            logger.warning(
                "Could not start a chat worker from the fork server; starting "
                "this one and those of the next %.0fs with spawn, which takes "
                "about 230 MB a worker and 3s a start",
                _FORK_SERVER_RETRY_S,
                exc_info=True,
            )
            self._make(mp.get_context("spawn"))
            self._proc.start()

    def _make(self, context: Any) -> None:
        """Make the queues and the process, not yet started, in *context*."""
        self._ctx = context
        self._in_q: "mp.Queue[tuple[str, Any]]" = context.Queue()
        self._out_q: "mp.Queue[tuple[str, Any]]" = context.Queue()
        self._proc = context.Process(
            target=_worker_loop,
            args=(self._in_q, self._out_q),
            daemon=True,
        )

    def is_alive(self) -> bool:
        return self._proc.is_alive()

    @property
    def startup_error(self) -> str | None:
        """Why the subprocess failed to start, or None if it hasn't failed."""
        return self._startup_error

    def submit(
        self,
        question: str,
        prediction: bool | None = None,
        target_db: str | None = None,
        subject_token: str | None = None,
        conversation_history: list[dict[str, str | None]] | None = None,
        evidence: str | None = None,
        user_id: str | None = None,
    ) -> None:
        """Ask *question*, optionally forcing the prediction/SQL branch.

        *prediction* mirrors the API parameter: True or False skips the
        classification step, None classifies as usual.
        *target_db* scopes the run to one connected database when set.
        *subject_token* is the caller's SSO JWT. When present the worker builds
        per-user connectors for this question instead of using the prewarmed
        ones, so SQL executes under that user's own Databricks grants.
        *evidence* is optional authoritative evidence kept separate from
        the question.
        *user_id* is who is asking: conversation memory is read from their
        transcripts alone, and not at all without one.

        A worker whose startup failed has no child reading the input pipe, so
        nothing is queued. ``events()`` then reports the startup error.
        """
        if self._startup_error is not None:
            return
        self._in_q.put(
            (
                _MSG_ASK,
                (
                    question,
                    prediction,
                    target_db,
                    subject_token,
                    conversation_history or [],
                    evidence,
                    user_id,
                ),
            )
        )

    def events(self) -> Generator[dict[str, Any] | None, None, None]:
        """Yield agent events for the current question.

        ``None`` is yielded when the queue is empty so the router can write
        an SSE heartbeat comment to keep proxies/load balancers happy.
        Returns when the worker emits ``done`` or the subprocess dies.
        Raises ``RuntimeError`` on a worker-reported error once the worker has
        finished the question, and right away if the worker failed to start.
        """

        if self._startup_error is not None:
            raise RuntimeError(f"chat worker failed to start: {self._startup_error}")
        error: str | None = None
        while True:
            try:
                tag, value = self._out_q.get(timeout=_QUEUE_POLL_S)
            except Empty:
                if not self._proc.is_alive():
                    break
                yield None
                continue
            if tag == _TAG_DONE:
                break
            if tag == _TAG_ERROR:
                # The child sends ``done`` after every error. Raising before
                # reading it leaves it queued on a worker that goes back to the
                # pool, and the next question asked of that worker reads it as
                # its own end -- then receives the answer to that question in
                # place of the following one, whoever asks it.
                error = str(value)
                continue
            if tag == _TAG_READY:
                # Drained from a previous-readiness or warm-replay; ignore.
                continue
            yield value  # _TAG_EVENT
        if error is not None:
            raise RuntimeError(error)

    def drain_until_ready(self, timeout: float | None = None) -> bool:
        """Block until the subprocess has finished its imports.

        Returns True once the worker reports READY. Returns False when the
        worker reports an init error or exits before READY — both record
        ``startup_error`` — or when *timeout* elapses while it is still
        warming. The queue is polled so a child that dies during startup
        (import error, bad environment, OOM) ends the wait instead of
        blocking it forever.
        """

        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            wait = _QUEUE_POLL_S
            if deadline is not None:
                wait = min(wait, max(deadline - time.monotonic(), 0.0))
            try:
                tag, value = self._out_q.get(timeout=wait)
            except Empty:
                if not self._proc.is_alive():
                    # The child may have queued its error just before exiting.
                    try:
                        tag, value = self._out_q.get_nowait()
                    except Empty:
                        self._startup_error = (
                            "worker exited during startup "
                            f"(exit code {self._proc.exitcode})"
                        )
                        return False
                elif deadline is not None and time.monotonic() >= deadline:
                    return False
                else:
                    continue
            if tag == _TAG_READY:
                return True
            if tag == _TAG_ERROR:
                self._startup_error = str(value)
                return False
            # Nothing else is sent before READY; ignore anything stray.

    def kill(self) -> None:
        proc = self._proc
        if not proc.is_alive():
            return
        proc.terminate()
        proc.join(timeout=_TERMINATE_GRACE_S)
        if proc.is_alive():
            proc.kill()
            proc.join(timeout=_TERMINATE_GRACE_S)


class WarmPool:
    """Keeps up to ``size`` prewarmed workers idle and ready.

    * ``acquire()`` — take an idle worker (or cold-start synchronously if
      none is there); does NOT immediately spawn a replacement, since the
      caller decides whether the acquired worker will be returned (natural
      end) or killed (cancel).
    * ``return_alive(w)`` — request finished naturally; if ``w`` is still
      alive and there is room, it goes back with the idle ones (no fresh
      spawn needed). A dead one is replaced by a spawn.
    * ``replace(w)`` — request was cancelled; kill ``w`` and spawn a new
      worker in the background if the pool is short of one.
    * ``refresh()`` — connections changed; every worker started before now
      is dropped: the idle ones and those still starting at once, a busy one
      when it comes back.

    All spawn work happens off the request thread so we never block a POST
    on subprocess startup unless no idle worker is there yet.
    """

    def __init__(self, size: int | None = None) -> None:
        self._size = warm_worker_count() if size is None else max(size, 1)
        self._lock = threading.Lock()
        self._idle: list[PrewarmedWorker] = []
        # Of the current generation: how many workers are on their way, and
        # the ones whose process is already up and importing.
        self._spawning = 0
        self._starting: list[PrewarmedWorker] = []
        self._generation = 0
        self._top_up()

    def _top_up(self, at_most: int | None = None) -> None:
        """Start workers until the idle and the starting ones make up ``size``.

        *at_most* caps how many this call starts. A worker lost to a cancel is
        made up for by one: the others missing from the idle list are busy and
        on their way back, and starting one for each of them as well would
        only start processes to kill them when the busy ones return.
        """
        with self._lock:
            self._idle = [w for w in self._idle if w.is_alive()]
            missing = max(self._size - len(self._idle) - self._spawning, 0)
            if at_most is not None:
                missing = min(missing, at_most)
            self._spawning += missing
            generation = self._generation
        for _ in range(missing):
            self._spawn_async(generation)

    def _spawn_async(self, generation: int) -> None:
        threading.Thread(
            target=self._spawn_sync, args=(generation,), daemon=True
        ).start()

    def _spawn_sync(self, generation: int) -> None:
        worker: PrewarmedWorker | None = None
        ready = False
        try:
            with self._lock:
                if generation != self._generation:
                    # A refresh came first and has started its own.
                    return
            worker = PrewarmedWorker()
            worker.generation = generation
            with self._lock:
                current = generation == self._generation
                if current:
                    # Where a refresh finds it, to stop it at once: left to
                    # finish its imports first, every refresh in a quick run
                    # of them would have a pool's worth of processes starting
                    # at the same time.
                    self._starting.append(worker)
            if current:
                # Block here (off the request path) until imports complete, so
                # ``acquire()`` is more likely to hand back a fully warm
                # worker. We don't enforce a timeout — initial imports can be
                # slow on cold caches and we'd rather wait than serve a
                # half-warm one.
                ready = worker.drain_until_ready()
        finally:
            with self._lock:
                current = generation == self._generation
                if current:
                    self._spawning -= 1
                    if worker in self._starting:
                        self._starting.remove(worker)
                keep = (
                    ready
                    and worker is not None
                    and current
                    and len(self._idle) < self._size
                )
                if keep:
                    self._idle.append(worker)
        if worker is None or keep:
            return
        if current and not ready:
            # Don't keep a worker that failed to start; ``acquire()``
            # cold-starts one and reports the failure. It is not started
            # again from here: the next question that finds no idle worker
            # starts its own and brings it back.
            logger.error("Idle chat worker failed to start: %s", worker.startup_error)
        # Otherwise returned workers filled the pool first, or a refresh has
        # made this one stale; either way it is a spare nobody will use.
        worker.kill()

    def acquire(self) -> PrewarmedWorker:
        with self._lock:
            while self._idle:
                w = self._idle.pop()
                if w.is_alive():
                    return w
            generation = self._generation
        # None idle — pay cold start synchronously this once.
        w = PrewarmedWorker()
        w.generation = generation
        if not w.drain_until_ready():
            # Hand the failed worker back anyway: its ``events()`` raises the
            # startup error, which the router streams as an error event, and
            # releasing it spawns a replacement.
            logger.error("Chat worker failed to start: %s", w.startup_error)
            w.kill()
        return w

    def return_alive(self, worker: PrewarmedWorker) -> None:
        if worker.is_alive():
            with self._lock:
                if (
                    worker.generation == self._generation
                    and len(self._idle) < self._size
                ):
                    self._idle.append(worker)
                    return
            # The pool is full, or the worker predates a refresh and still
            # holds the connections from before it.
            self._discard(worker)
        self._top_up(at_most=1)

    def _discard(self, worker: PrewarmedWorker) -> None:
        """Kill a worker nobody will use, without making the caller wait.

        The caller is a run on its way to telling its stream that it is over,
        and a kill can take seconds.
        """
        threading.Thread(target=worker.kill, daemon=True).start()

    def replace(self, worker: PrewarmedWorker) -> None:
        worker.kill()
        self._top_up(at_most=1)

    def refresh(self) -> None:
        """Replace the idle workers; a busy one is dropped when it is returned."""
        for worker in self._drop_generation():
            # Not waited for: the caller is a request that saved a connection.
            self._discard(worker)
        self._top_up()

    def shutdown(self) -> None:
        """Tear down on server shutdown so we don't leak orphaned subprocs."""

        for worker in self._drop_generation():
            worker.kill()

    def _drop_generation(self) -> list[PrewarmedWorker]:
        """Start a new generation; the idle and the starting workers of the old.

        A busy worker is not among them: it finds itself stale when it is
        returned.
        """
        with self._lock:
            self._generation += 1
            self._spawning = 0
            dropped = self._idle + self._starting
            self._idle, self._starting = [], []
        return dropped


_pool: WarmPool | None = None
_pool_lock = threading.Lock()


def get_pool() -> WarmPool:
    """Lazily-initialised module-level pool. Safe under thread races."""

    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = WarmPool()
        return _pool


def shutdown_pool() -> None:
    global _pool
    with _pool_lock:
        pool = _pool
        _pool = None
    if pool is not None:
        pool.shutdown()


def refresh_chat_workers() -> None:
    """Replace the warm workers so the next requests load fresh connectors."""
    get_pool().refresh()
