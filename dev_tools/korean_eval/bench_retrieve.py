# SPDX-License-Identifier: Apache-2.0

"""Time the agent's ``retrieve`` tool and record what it returns.

Runs every evaluation question as one catalog search against the store in
``.env``, with no chat model involved::

    uv run --no-sync python dev_tools/korean_eval/bench_retrieve.py --out before.json
    # change the code
    uv run --no-sync python dev_tools/korean_eval/bench_retrieve.py --out after.json \\
        --compare before.json

Prints the wall time per search and, when the embedding endpoint is
``local_models.py``, how many embedding requests one search made. ``--compare``
reports every search whose text differs from the earlier run, which is how a
change that should only make search faster is shown to leave it alone.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from auto_ontology.env import load_env  # noqa: E402

load_env()


def _stats(reset: bool = False) -> dict:
    """Request counts from ``local_models.py``, or ``{}`` for another endpoint."""
    base = os.environ.get("EMBED_ENDPOINT", "").rstrip("/")
    root = base[: -len("/v1")] if base.endswith("/v1") else base
    try:
        if reset:
            request = urllib.request.Request(f"{root}/stats/reset", data=b"{}")
            urllib.request.urlopen(request, timeout=5).close()
            return {}
        with urllib.request.urlopen(f"{root}/stats", timeout=5) as response:
            return json.load(response)
    except Exception:  # noqa: BLE001 — counting is optional
        return {}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True, help="where to write the results")
    parser.add_argument("--compare", help="an earlier --out file to compare with")
    parser.add_argument("--target-db", default="korean_smb")
    parser.add_argument("--repeat", type=int, default=3, help="timed runs per query")
    args = parser.parse_args()

    import questions
    import questions_hard
    from auto_ontology.connectors import get_connectors
    from auto_ontology.retrieval.text_to_sql.react import catalog
    from auto_ontology.retrieval.text_to_sql.react.context import ToolContext

    connectors = get_connectors()
    queries = [q["question"] for q in questions.QUESTIONS]
    queries += [q["question"] for q in questions_hard.QUESTIONS]

    def search(query: str) -> str:
        ctx = ToolContext(
            connectors=connectors, database_name=args.target_db, question=query
        )
        return catalog.retrieve(ctx, query)

    search(queries[0])  # warm the pools and the clients
    results: dict[str, str] = {}
    times: list[float] = []
    embeds: list[float] = []
    for query in queries:
        best = float("inf")
        for attempt in range(max(args.repeat, 1)):
            if attempt == 0:
                _stats(reset=True)
            started = time.perf_counter()
            text = search(query)
            best = min(best, time.perf_counter() - started)
            if attempt == 0:
                counted = _stats().get("embedding_requests")
                if counted is not None:
                    embeds.append(counted)
        results[query] = text
        times.append(best)

    Path(args.out).write_text(
        json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    times_ms = sorted(t * 1000 for t in times)
    print(f"searches: {len(queries)}")
    print(
        f"time per search: median {statistics.median(times_ms):.1f} ms, "
        f"p95 {times_ms[int(len(times_ms) * 0.95) - 1]:.1f} ms"
    )
    if embeds:
        print(f"embedding requests per search: {statistics.mean(embeds):.2f}")
    if args.compare:
        earlier = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        changed = [q for q in queries if earlier.get(q) != results[q]]
        print(f"searches whose result changed: {len(changed)} of {len(queries)}")
        for query in changed[:10]:
            print(f"  - {query}")


if __name__ == "__main__":
    main()
