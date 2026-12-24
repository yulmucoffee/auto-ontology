# SPDX-License-Identifier: Apache-2.0

"""How a chat worker's process is started: forked from a loaded one, or spawned."""

import gc
import logging
import subprocess
import sys
from typing import Any

import pytest
from pytest import LogCaptureFixture, MonkeyPatch

from auto_ontology.server.chat import worker as worker_module

_AGENT = "auto_ontology.retrieval.text_to_sql.pipeline"
_BUILDS_CLIENTS = "auto_ontology.retrieval.text_to_sql.main"


def _platform(monkeypatch: MonkeyPatch, name: str, methods: list[str]) -> None:
    monkeypatch.setattr(worker_module.sys, "platform", name)
    monkeypatch.setattr(worker_module.mp, "get_all_start_methods", lambda: methods)
    worker_module._start_method.cache_clear()


def test_linux_forks_its_workers_unless_told_to_spawn(monkeypatch: MonkeyPatch) -> None:
    _platform(monkeypatch, "linux", ["fork", "spawn", "forkserver"])
    monkeypatch.delenv("CHAT_WORKER_START", raising=False)
    assert worker_module.worker_start_method() == "forkserver"
    monkeypatch.setenv("CHAT_WORKER_START", " Spawn ")
    assert worker_module.worker_start_method() == "spawn"
    monkeypatch.setenv("CHAT_WORKER_START", "forkserver")
    assert worker_module.worker_start_method() == "forkserver"


def test_other_platforms_spawn_unless_told_to_fork(
    monkeypatch: MonkeyPatch, caplog: LogCaptureFixture
) -> None:
    _platform(monkeypatch, "darwin", ["spawn", "fork", "forkserver"])
    monkeypatch.delenv("CHAT_WORKER_START", raising=False)
    assert worker_module.worker_start_method() == "spawn"
    monkeypatch.setenv("CHAT_WORKER_START", "forkserver")
    assert worker_module.worker_start_method() == "forkserver"

    # Asked for where there is none.
    _platform(monkeypatch, "win32", ["spawn"])
    with caplog.at_level(logging.WARNING):
        assert worker_module.worker_start_method() == "spawn"
    assert "not available" in caplog.text


def test_an_unknown_start_method_is_said_and_the_default_used(
    monkeypatch: MonkeyPatch, caplog: LogCaptureFixture
) -> None:
    _platform(monkeypatch, "linux", ["fork", "spawn", "forkserver"])
    monkeypatch.setenv("CHAT_WORKER_START", "threads")
    with caplog.at_level(logging.WARNING):
        assert worker_module.worker_start_method() == "forkserver"
        # Said once, not at every worker that starts.
        assert worker_module.worker_start_method() == "forkserver"
    assert caplog.text.count("threads") == 1


def _what_a_worker_starts_with(out_q: Any) -> None:
    """Runs in a process started the way a worker is."""
    out_q.put(
        {
            "frozen": gc.get_freeze_count(),
            "agent": _AGENT in sys.modules,
            "client_library": "openai.resources" in sys.modules,
            "builds_clients": _BUILDS_CLIENTS in sys.modules,
        }
    )


@pytest.mark.skipif(sys.platform != "linux", reason="workers are forked on Linux only")
def test_a_forked_worker_starts_with_the_agent_already_loaded(
    monkeypatch: MonkeyPatch,
) -> None:
    """The real fork server: one start of it, about as long as one cold start."""
    monkeypatch.delenv("CHAT_WORKER_START", raising=False)
    monkeypatch.setattr(worker_module, "_spawn_until", 0.0)
    worker_module._start_method.cache_clear()
    context = worker_module._context()
    assert context.get_start_method() == "forkserver"

    out_q = context.Queue()
    process = context.Process(
        target=_what_a_worker_starts_with, args=(out_q,), daemon=True
    )
    process.start()
    try:
        found = out_q.get(timeout=120)
    finally:
        process.join(timeout=10)
        if process.is_alive():
            process.kill()

    assert found["agent"] and found["client_library"]
    # The module that builds the model clients as it is imported is left for
    # the worker: a client built before the fork would be every worker's.
    assert not found["builds_clients"]
    # Far more than is frozen in this process: the agent's modules, frozen in
    # the process the child was forked from, after it had imported them.
    assert found["frozen"] > gc.get_freeze_count() + 100_000


def test_loading_the_agent_ahead_builds_no_model_client() -> None:
    """In a process of its own, as the fork server loads it."""
    code = (
        "import sys\n"
        "import auto_ontology.utils.llm_invoke as llm_invoke\n"
        "built = []\n"
        "llm_invoke._build_client = lambda **kwargs: built.append(kwargs)\n"
        "import auto_ontology.server.chat.worker_preload\n"
        f"print(len(built), {_BUILDS_CLIENTS!r} in sys.modules)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=300,
        check=True,
    )
    assert done.stdout.split()[-2:] == ["0", "False"]


class _Process:
    def __init__(self, error: BaseException | None) -> None:
        self._error = error
        self.started = False

    def start(self) -> None:
        if self._error is not None:
            raise self._error
        self.started = True


class _Context:
    """A multiprocessing context whose processes start, or fail with *error*."""

    def __init__(self, method: str, error: BaseException | None = None) -> None:
        self._method = method
        self._error = error
        self.processes: list[_Process] = []

    def get_start_method(self) -> str:
        return self._method

    def set_forkserver_preload(self, modules: list[str]) -> None:
        self.preload = modules

    def Queue(self) -> object:
        return object()

    def Process(self, **_: Any) -> _Process:
        self.processes.append(_Process(self._error))
        return self.processes[-1]


def _contexts(
    monkeypatch: MonkeyPatch, **errors: BaseException | None
) -> dict[str, _Context]:
    contexts = {
        method: _Context(method, errors.get(method))
        for method in ("forkserver", "spawn")
    }
    _platform(monkeypatch, "linux", ["fork", "spawn", "forkserver"])
    monkeypatch.setattr(worker_module.mp, "get_context", contexts.__getitem__)
    monkeypatch.setattr(worker_module, "_spawn_until", 0.0)
    monkeypatch.delenv("CHAT_WORKER_START", raising=False)
    return contexts


def test_the_fork_server_is_told_what_to_load(monkeypatch: MonkeyPatch) -> None:
    contexts = _contexts(monkeypatch)

    worker = worker_module.PrewarmedWorker()

    assert contexts["forkserver"].preload == [worker_module._PRELOAD_MODULE]
    assert worker._proc.started
    assert contexts["spawn"].processes == []


@pytest.mark.parametrize(
    "error",
    [OSError("no temporary directory"), EOFError("unexpected EOF")],
    ids=["could not start", "died with the request in hand"],
)
def test_a_worker_the_fork_server_cannot_start_is_spawned(
    monkeypatch: MonkeyPatch, caplog: LogCaptureFixture, error: BaseException
) -> None:
    contexts = _contexts(monkeypatch, forkserver=error)

    with caplog.at_level(logging.WARNING):
        worker = worker_module.PrewarmedWorker()

    assert worker._proc is contexts["spawn"].processes[0]
    assert worker._proc.started
    assert "spawn" in caplog.text

    # The ones after it do not wait for a fork server that is not there.
    worker_module.PrewarmedWorker()
    assert len(contexts["forkserver"].processes) == 1
    assert len(contexts["spawn"].processes) == 2


def test_the_fork_server_is_tried_again_after_a_while(
    monkeypatch: MonkeyPatch,
) -> None:
    contexts = _contexts(monkeypatch, forkserver=OSError("too many open files"))
    monkeypatch.setattr(worker_module, "_FORK_SERVER_RETRY_S", 0.0)

    worker_module.PrewarmedWorker()
    contexts["forkserver"]._error = None
    worker = worker_module.PrewarmedWorker()

    assert worker._proc is contexts["forkserver"].processes[1]
    assert worker._proc.started


def test_a_queue_that_cannot_be_made_is_not_taken_for_a_dead_fork_server(
    monkeypatch: MonkeyPatch,
) -> None:
    contexts = _contexts(monkeypatch)

    def no_queue() -> object:
        raise OSError("too many open files")

    monkeypatch.setattr(contexts["forkserver"], "Queue", no_queue)

    with pytest.raises(OSError, match="too many open files"):
        worker_module.PrewarmedWorker()

    assert worker_module._spawn_until == 0.0
    assert contexts["spawn"].processes == []


def test_a_spawn_that_fails_is_not_tried_twice(monkeypatch: MonkeyPatch) -> None:
    contexts = _contexts(monkeypatch, spawn=OSError("out of processes"))
    monkeypatch.setenv("CHAT_WORKER_START", "spawn")

    with pytest.raises(OSError, match="out of processes"):
        worker_module.PrewarmedWorker()

    assert len(contexts["spawn"].processes) == 1
    assert contexts["forkserver"].processes == []
