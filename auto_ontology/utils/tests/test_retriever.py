# SPDX-FileCopyrightText: Copyright (c) 2024-2026, NVIDIA CORPORATION & AFFILIATES.
# All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from typing import Any

import httpx
import openai
import pytest

from auto_ontology.utils import retriever as retriever_mod
from auto_ontology.utils.embedding import EmbedParams

_REQUEST = httpx.Request("POST", "http://embed/v1/embeddings")


def _status(cls: type, code: int) -> Exception:
    return cls(
        f"Error code: {code}",
        response=httpx.Response(code, request=_REQUEST),
        body=None,
    )


@pytest.mark.parametrize(
    "exc, transient",
    [
        (openai.APITimeoutError(request=_REQUEST), True),
        (_status(openai.InternalServerError, 502), True),
        (_status(openai.RateLimitError, 429), True),
        (_status(openai.AuthenticationError, 401), False),
        (ValueError("Cannot search for a blank query."), False),
        (RuntimeError("upstream said 503 Service Unavailable"), False),
        (ValueError("Connection string is not set: Timeout"), False),
    ],
    ids=["timeout", "502", "429", "401", "blank", "503-text", "timeout-text"],
)
def test_classification(exc: Exception, transient: bool) -> None:
    assert retriever_mod._is_transient(exc) is transient


class _Store:
    def retrieval(self, vectors: list, top_k: int, where: Any) -> list[list[dict]]:
        return [[{"text": "orders", "metadata": {"id": "t1"}, "_distance": 0.1}]]


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []
    monkeypatch.setattr(retriever_mod.time, "sleep", waits.append)
    return waits


def _retriever(monkeypatch: pytest.MonkeyPatch, outcomes: list[Any]) -> Any:
    def _embed(texts: list[str], params: Any, input_type: str, **kw: Any) -> list:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return [outcome]

    monkeypatch.setattr(retriever_mod, "embed_texts", _embed)
    return retriever_mod.Retriever(_Store(), EmbedParams("m", "http://embed"))


def test_query_retries_a_timeout(
    monkeypatch: pytest.MonkeyPatch, slept: list[float]
) -> None:
    outcomes = [openai.APITimeoutError(request=_REQUEST), [1.0, 0.0]]
    retriever = _retriever(monkeypatch, outcomes)

    hits = retriever.query("orders")

    assert [hit["metadata"]["id"] for hit in hits] == ["t1"]
    assert len(slept) == 1


def test_query_raises_once_attempts_run_out(
    monkeypatch: pytest.MonkeyPatch, slept: list[float]
) -> None:
    outcomes: list[Any] = [
        openai.APIConnectionError(request=_REQUEST) for _ in range(3)
    ]
    retriever = _retriever(monkeypatch, outcomes)

    with pytest.raises(openai.APIConnectionError):
        retriever.query("orders")
    assert len(slept) == 2


def test_query_does_not_retry_a_client_error(
    monkeypatch: pytest.MonkeyPatch, slept: list[float]
) -> None:
    outcomes = [_status(openai.AuthenticationError, 401), [1.0, 0.0]]
    retriever = _retriever(monkeypatch, outcomes)

    with pytest.raises(openai.AuthenticationError):
        retriever.query("orders")
    assert slept == []


def _counting_embed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    embedded: list[str] = []

    def _embed(texts: list[str], params: Any, input_type: str, **kw: Any) -> list:
        embedded.extend(texts)
        return [[float(len(embedded)), 0.0] for _ in texts]

    monkeypatch.setattr(retriever_mod, "embed_texts", _embed)
    return embedded


def test_a_text_is_embedded_once_inside_the_shared_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedded = _counting_embed(monkeypatch)
    # Two retrievers, as the semantic and the physical collection have, built
    # from equal parameters rather than from one object.
    semantic = retriever_mod.Retriever(_Store(), EmbedParams("m", "http://embed"))
    physical = retriever_mod.Retriever(_Store(), EmbedParams("m", "http://embed"))

    with retriever_mod.shared_query_embeddings():
        semantic.query("orders")
        semantic.query("orders", vdb_kwargs={"where": {"label": "Term"}})
        physical.query("orders")
        with retriever_mod.shared_query_embeddings():
            physical.query("customers")
        physical.query("customers")

    assert embedded == ["orders", "customers"]


def test_every_call_embeds_outside_the_shared_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedded = _counting_embed(monkeypatch)
    retriever = retriever_mod.Retriever(_Store(), EmbedParams("m", "http://embed"))

    with retriever_mod.shared_query_embeddings():
        retriever.query("orders")
    retriever.query("orders")

    assert embedded == ["orders", "orders"]


def test_another_model_is_not_served_a_shared_vector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedded = _counting_embed(monkeypatch)

    with retriever_mod.shared_query_embeddings():
        first = retriever_mod.embed_query("orders", EmbedParams("m", "http://embed"))
        other = retriever_mod.embed_query("orders", EmbedParams("n", "http://embed"))

    assert embedded == ["orders", "orders"]
    assert first != other


def test_a_failed_embedding_is_not_shared(
    monkeypatch: pytest.MonkeyPatch, slept: list[float]
) -> None:
    outcomes = [_status(openai.AuthenticationError, 401), [1.0, 0.0]]
    retriever = _retriever(monkeypatch, outcomes)

    with retriever_mod.shared_query_embeddings():
        with pytest.raises(openai.AuthenticationError):
            retriever.query("orders")
        hits = retriever.query("orders")

    assert [hit["metadata"]["id"] for hit in hits] == ["t1"]
    assert outcomes == []
