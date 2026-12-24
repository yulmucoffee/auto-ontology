# SPDX-License-Identifier: Apache-2.0

"""Measure what a filtered vector search loses on a catalog too big to scan.

The agent searches the vector store one label at a time (``Term``,
``ColumnAttribute``, ...). The HNSW index knows nothing about the label: it
hands Postgres its nearest candidates and the ``WHERE`` then drops the ones of
another label, so a label that is rare among the neighbours can come back short
or empty although matching rows exist. The fixture databases are small enough
that Postgres scans them instead, so this never shows there.

This builds a synthetic catalog in a scratch collection (``vdb.bench_filtered``)
shaped like a compiled semantic layer -- per table one Term, a dozen
ColumnAttributes and now and then a definition, tables grouped into subject
areas -- and compares the store's search with an exact scan of the same rows::

    uv run --no-sync python dev_tools/korean_eval/bench_filtered_search.py

Give it the width your embedding model produces (``--dimensions``): whether
Postgres takes the index or scans the table depends on it, and so does what an
index setting does to the plan.

Needs only the store in ``.env`` (``POSTGRES_*``); no model endpoint is called.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
from typing import Any

import numpy as np
import psycopg

from auto_ontology.env import load_env

load_env()

COLLECTION = "bench_filtered"
#: What the agent asks for per label (``react.catalog._PER_LABEL_K``).
ASKED = {"Term": 8, "ColumnAttribute": 15, "SqlAttribute": 3}


def _unit(vectors: np.ndarray) -> np.ndarray:
    return vectors / np.linalg.norm(vectors, axis=-1, keepdims=True)


def build_catalog(
    tables: int, databases: int, dimensions: int, seed: int
) -> tuple[list[tuple[str, str, np.ndarray]], np.ndarray]:
    """Rows as ``(database, label, vector)`` and one centre per table."""
    rng = np.random.default_rng(seed)
    areas = _unit(rng.normal(size=(max(tables // 20, 1), dimensions)))
    rows: list[tuple[str, str, np.ndarray]] = []
    centres = np.empty((tables, dimensions))
    for table in range(tables):
        # Neighbouring tables of one database share a subject area, so an
        # area's rows are spread over every database rather than held by one.
        area = areas[(table // databases) % len(areas)]
        centre = _unit(area + 0.9 * _unit(rng.normal(size=dimensions)))
        centres[table] = centre
        database = f"db{table % databases}"

        def near(spread: float) -> np.ndarray:
            return _unit(centre + spread * _unit(rng.normal(size=dimensions)))

        rows.append((database, "Term", near(0.5)))
        for _ in range(int(rng.integers(8, 17))):
            rows.append((database, "ColumnAttribute", near(0.7)))
        if rng.random() < 0.15:
            rows.append((database, "SqlAttribute", near(0.7)))
    return rows, centres


def load(conn: psycopg.Connection, rows: list, dimensions: int) -> None:
    with conn.cursor() as cur:
        cur.execute("CREATE SCHEMA IF NOT EXISTS vdb")
        cur.execute(f"DROP TABLE IF EXISTS vdb.{COLLECTION}")
        # The same columns and index PostgresVDB creates.
        cur.execute(
            f"""CREATE TABLE vdb.{COLLECTION} (
                langchain_id uuid PRIMARY KEY,
                content text NOT NULL,
                embedding halfvec({dimensions}) NOT NULL,
                database_name varchar(100),
                label varchar(100),
                langchain_metadata json)"""
        )
        with cur.copy(
            f"COPY vdb.{COLLECTION} (langchain_id, content, embedding, "
            "database_name, label, langchain_metadata) FROM STDIN"
        ) as copy:
            for index, (database, label, vector) in enumerate(rows):
                text = "[" + ",".join(f"{v:.5f}" for v in vector) + "]"
                metadata = json.dumps({"id": index, "label": label})
                copy.write(
                    f"{uuid.uuid4()}\trow {index}\t{text}\t{database}\t{label}"
                    f"\t{metadata}\n"
                )
        cur.execute(
            f"CREATE INDEX ON vdb.{COLLECTION} USING hnsw (embedding halfvec_cosine_ops)"
        )
        cur.execute(f"ANALYZE vdb.{COLLECTION}")
    conn.commit()


def exact(
    conn: psycopg.Connection, vector: np.ndarray, label: str, database: str, k: int
) -> list[int]:
    literal = "[" + ",".join(f"{v:.5f}" for v in vector) + "]"
    with conn.cursor() as cur:
        cur.execute("SET LOCAL enable_indexscan = off")
        cur.execute(
            f"""SELECT (langchain_metadata->>'id')::int FROM vdb.{COLLECTION}
                WHERE label = %s AND database_name = %s
                ORDER BY embedding <=> %s::halfvec LIMIT %s""",
            (label, database, literal, k),
        )
        found = [row[0] for row in cur.fetchall()]
    conn.rollback()
    return found


def measure(
    tables: int, databases: int, dimensions: int, queries: int, plain_scan: bool
) -> dict:
    from auto_ontology.infra.postgres import get_postgres_connection_string
    from auto_ontology.vdb import postgres as vdb_postgres
    from auto_ontology.vdb.postgres import PostgresVDB

    if plain_scan:
        PostgresVDB._search_options = lambda self: None  # type: ignore[method-assign]
    url = get_postgres_connection_string()
    rows, centres = build_catalog(tables, databases, dimensions, seed=7)
    report: dict = {
        "rows": len(rows),
        "tables": tables,
        "databases": databases,
        "dimensions": dimensions,
        "scan": "plain" if plain_scan else "as the app searches",
    }
    with psycopg.connect(url) as conn:
        try:
            load(conn, rows, dimensions)
            vdb_postgres._known_tables.discard((url, "vdb", COLLECTION))
            store = PostgresVDB(
                connection_string=url,
                collection_name=COLLECTION,
                schema_name="vdb",
                vector_size=dimensions,
            )
            rng = np.random.default_rng(11)
            for label, k in ASKED.items():
                report[label] = _measure_label(
                    conn, store, centres, rng, label, k, databases, queries
                )
        finally:
            # Also after a failure or Ctrl-C: the scratch table is large.
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute(f"DROP TABLE IF EXISTS vdb.{COLLECTION}")
            conn.commit()
    return report


def _measure_label(
    conn: psycopg.Connection,
    store: Any,
    centres: np.ndarray,
    rng: np.random.Generator,
    label: str,
    k: int,
    databases: int,
    queries: int,
) -> dict:
    """The store's search against an exact scan, over *queries* searches."""
    tables, dimensions = centres.shape
    filled, recall, empty, top1, times = [], [], 0, [], []
    for _ in range(queries):
        table = int(rng.integers(0, tables))
        question = _unit(centres[table] + 0.6 * _unit(rng.normal(size=dimensions)))
        database = f"db{table % databases}"
        truth = exact(conn, question, label, database, k)
        if not truth:
            continue
        started = time.perf_counter()
        hits = store.retrieval(
            [question.tolist()],
            top_k=k,
            where={"label": label, "database_name": database},
        )[0]
        times.append((time.perf_counter() - started) * 1000)
        got = [int(hit["metadata"]["id"]) for hit in hits]
        filled.append(len(got) / len(truth))
        recall.append(len(set(got) & set(truth)) / len(truth))
        top1.append(bool(got) and got[0] == truth[0])
        empty += not got
    if not filled:
        # A catalog this small has no row of the label in any database asked.
        return {"asked": k, "searches": 0}
    return {
        "asked": k,
        "returned_share": round(statistics.mean(filled), 3),
        "recall": round(statistics.mean(recall), 3),
        "best_match_found": round(statistics.mean(top1), 3),
        "empty_searches": empty,
        "searches": len(filled),
        "median_ms": round(statistics.median(times), 2),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--dimensions",
        type=int,
        default=1024,
        help="vector width; use your embedding model's (default 1024)",
    )
    parser.add_argument("--queries", type=int, default=200)
    parser.add_argument(
        "--shape",
        action="append",
        help="TABLES:DATABASES, repeatable (default 300:1, 3000:1, 3000:5)",
    )
    parser.add_argument(
        "--plain-scan",
        action="store_true",
        help="search without the store's index settings, as before they were added",
    )
    args = parser.parse_args()
    shapes = args.shape or ["300:1", "3000:1", "3000:5"]
    for shape in shapes:
        tables, databases = (int(part) for part in shape.split(":"))
        report = measure(
            tables, databases, args.dimensions, args.queries, args.plain_scan
        )
        print(json.dumps(report, ensure_ascii=False))
        sys.stdout.flush()


if __name__ == "__main__":
    main()
