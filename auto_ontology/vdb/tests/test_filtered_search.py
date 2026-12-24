# SPDX-License-Identifier: Apache-2.0

"""A filtered search finds its rows when nearer rows of another label surround them.

The store's searches all filter on ``label`` and ``database_name``, which the
HNSW index does not know. The first test shows a plain index search losing the
rows, so the second is known to test something.
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from langchain_core.documents import Document
from langchain_postgres.v2.indexes import QueryOptions

from auto_ontology.infra.postgres import get_postgres_connection_string
from auto_ontology.vdb import postgres as vdb_postgres
from auto_ontology.vdb.postgres import PostgresVDB, _release, _ResumedScan

#: Several times the 40 rows the index gathers in one pass (``hnsw.ef_search``),
#: all nearer the query than a Term.
_TABLES = 300
_DIMENSIONS = 8
_QUERY = [1.0] + [0.0] * (_DIMENSIONS - 1)


def _vector(*leading: float) -> str:
    """*leading* padded with zeros to the collection's width, as a literal."""
    values = list(leading) + [0.0] * (_DIMENSIONS - len(leading))
    return "[" + ",".join(str(value) for value in values) + "]"


def _table_vectors() -> list[str]:
    """Scattered around the query, each within 0.25 of it; the terms start at 0.4.

    Scattered rather than lined up: rows a hair apart tie on distance, and the
    index then links so few of them that a scan cannot walk past them at all.
    """
    scatter = random.Random(7)
    return [
        _vector(1.0, *(scatter.uniform(-0.3, 0.3) for _ in range(_DIMENSIONS - 1)))
        for _ in range(_TABLES)
    ]


class _IndexOnly(QueryOptions):
    """*settings*, on a search the planner may not answer with a table scan.

    The collection is small enough that Postgres would otherwise scan it,
    which finds every row whatever the index does.
    """

    def __init__(self, settings: list[str]) -> None:
        self.settings = settings

    def to_parameter(self) -> list[str]:
        return ["enable_seqscan = off", *self.settings]

    def to_string(self) -> str:
        return ", ".join(self.to_parameter())


@pytest.fixture
def collection() -> Iterator[str]:
    """An HNSW-indexed collection: many tables near the query, three terms far."""
    name = f"probe_{uuid.uuid4().hex[:8]}"
    try:
        conn = psycopg.connect(get_postgres_connection_string(), connect_timeout=3)
    except Exception as exc:  # noqa: BLE001 -- no database, nothing to assert
        pytest.skip(f"postgres not reachable: {exc}")

    with conn:
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            cur.execute("CREATE SCHEMA IF NOT EXISTS vdb")
            cur.execute(
                f"CREATE TABLE vdb.{name} ("
                "  langchain_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),"
                "  content text,"
                f"  embedding halfvec({_DIMENSIONS}),"
                "  database_name varchar(100),"
                "  label varchar(100),"
                "  langchain_metadata json)"
            )
            rows = [
                (f"table {n}", vector, "sales", "Table")
                for n, vector in enumerate(_table_vectors())
            ] + [
                ("term far", _vector(0.0, 1.0), "sales", "Term"),
                ("term near", _vector(0.6, 0.8), "sales", "Term"),
                ("term elsewhere", _vector(1.0), "other", "Term"),
            ]
            cur.executemany(
                f"INSERT INTO vdb.{name} "
                "(content, embedding, database_name, label, langchain_metadata) "
                "VALUES (%s, %s, %s, %s, '{}')",
                rows,
            )
            cur.execute(
                f"CREATE INDEX ON vdb.{name} USING hnsw (embedding halfvec_cosine_ops)"
            )
        conn.commit()
    try:
        yield name
    finally:
        with psycopg.connect(get_postgres_connection_string()) as cleanup:
            with cleanup.cursor() as cur:
                cur.execute(f"DROP TABLE IF EXISTS vdb.{name}")
            cleanup.commit()


def _terms(
    name: str, monkeypatch: pytest.MonkeyPatch, settings: list[str]
) -> list[str]:
    monkeypatch.setattr(
        PostgresVDB, "_search_options", lambda self: _IndexOnly(settings)
    )
    store = PostgresVDB(
        connection_string=get_postgres_connection_string(),
        schema_name="vdb",
        collection_name=name,
        vector_size=_DIMENSIONS,
    )
    hits = store.retrieval(
        [_QUERY], top_k=2, where={"label": "Term", "database_name": "sales"}
    )[0]
    return [hit["text"] for hit in hits]


def test_a_plain_index_search_misses_the_label(
    collection: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _terms(collection, monkeypatch, ["hnsw.iterative_scan = off"]) == []


def test_the_stores_search_finds_the_label(
    collection: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _ResumedScan().to_parameter()

    assert _terms(collection, monkeypatch, settings) == ["term near", "term far"]


def test_hits_are_returned_nearest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    class _OutOfOrder:
        def similarity_search_with_score_by_vector(
            self, **kwargs: Any
        ) -> list[tuple[Document, float]]:
            return [
                (Document(page_content="second"), 0.2),
                (Document(page_content="first"), 0.1),
                (Document(page_content="third"), 0.3),
            ]

    monkeypatch.setattr(PostgresVDB, "_get_store", lambda self: _OutOfOrder())
    store = PostgresVDB(connection_string=get_postgres_connection_string())

    hits = store.retrieval([_QUERY], top_k=3)[0]

    assert [hit["text"] for hit in hits] == ["first", "second", "third"]


@pytest.mark.parametrize(
    "version, expected",
    [
        ("0.8.1", (0, 8, 1)),
        ("0.10.0", (0, 10, 0)),
        ("0.8.0-dev", (0, 8)),
        ("", ()),
    ],
)
def test_release(version: str, expected: tuple[int, ...]) -> None:
    assert _release(version) == expected


class _Server:
    """Stands in for a connection to a server with pgvector *version*."""

    def __init__(self, version: str | None) -> None:
        self.version = version

    def __enter__(self) -> "_Server":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def cursor(self) -> "_Server":
        return self

    def execute(self, statement: str) -> None:
        assert "pg_extension" in statement

    def fetchone(self) -> tuple[str] | None:
        return None if self.version is None else (self.version,)


@pytest.fixture(name="asked")
def asked_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """Answer the version lookup from a list: a version, ``None`` for no
    extension, or an exception to raise. Emptied as the lookups are made."""
    answers: list[Any] = []

    def _connect(*args: Any, **kwargs: Any) -> _Server:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return _Server(answer)

    monkeypatch.setattr(vdb_postgres.psycopg, "connect", _connect)
    # What an earlier test learned about this server must not answer for it.
    monkeypatch.setattr(vdb_postgres, "_resumable", {})
    yield answers


def _store() -> PostgresVDB:
    return PostgresVDB(connection_string="postgresql://unused")


@pytest.mark.parametrize("version", ["0.8.0", "0.8.1", "0.10.0", "1.0.0"])
def test_the_scan_resumes_where_the_server_can(asked: list[Any], version: str) -> None:
    asked.append(version)

    options = _store()._search_options()

    assert options is not None
    assert options.to_parameter() == ["hnsw.iterative_scan = relaxed_order"]


@pytest.mark.parametrize("version", ["0.7.4", "0.5.1", None])
def test_an_older_server_is_sent_no_setting(
    asked: list[Any], version: str | None
) -> None:
    """It rejects the setting, which would fail -- and so empty -- every search."""
    asked.append(version)

    assert _store()._search_options() is None


def test_the_server_is_asked_once(asked: list[Any]) -> None:
    """Stores are built per call on the write paths; the answer does not change."""
    asked.append("0.8.1")

    first, second = _store()._search_options(), _store()._search_options()

    assert first is not None and second is not None
    assert asked == []


def test_an_unreadable_version_is_not_guessed(asked: list[Any]) -> None:
    """Raised, and asked again by the next store, not kept as "cannot resume"."""
    asked.extend([psycopg.OperationalError("connection refused"), "0.8.1"])

    with pytest.raises(psycopg.OperationalError):
        _store()._search_options()

    assert _store()._search_options() is not None
