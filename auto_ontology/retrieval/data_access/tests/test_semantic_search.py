# SPDX-License-Identifier: Apache-2.0

from typing import Any

import pytest

from auto_ontology.retrieval.data_access import semantic_search
from auto_ontology.utils import retriever as retriever_mod
from auto_ontology.utils.embedding import EmbedParams


class _Store:
    metadata_filter_format = "dict"

    def __init__(self) -> None:
        self.searches: list[tuple[list[float], Any]] = []

    def retrieval(self, vectors: list, top_k: int, where: Any) -> list[list[dict]]:
        self.searches.append((vectors[0], where))
        label = where["label"]
        return [
            [
                {
                    "text": label,
                    "metadata": {"id": f"{label}-1", "label": label},
                    "_distance": 0.1,
                }
            ]
        ]


def test_one_embedding_serves_every_label(monkeypatch: pytest.MonkeyPatch) -> None:
    embedded: list[str] = []

    def _embed(texts: list[str], params: Any, input_type: str, **kw: Any) -> list:
        embedded.extend(texts)
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(retriever_mod, "embed_texts", _embed)
    store = _Store()
    retriever = retriever_mod.Retriever(store, EmbedParams("m", "http://embed"))

    rows = semantic_search.search_semantic_index(
        retriever,
        "monthly revenue",
        label_filter=["Term", "ColumnAttribute", "SqlAttribute"],
        database_name="sales",
    )

    assert embedded == ["monthly revenue"]
    assert sorted(where["label"] for _, where in store.searches) == [
        "ColumnAttribute",
        "SqlAttribute",
        "Term",
    ]
    assert {vector[0] for vector, _ in store.searches} == {1.0}
    assert sorted(row["id"] for row in rows) == [
        "ColumnAttribute-1",
        "SqlAttribute-1",
        "Term-1",
    ]
