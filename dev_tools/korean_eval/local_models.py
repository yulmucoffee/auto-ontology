# SPDX-License-Identifier: Apache-2.0

"""Stand-in model endpoints, to run the app end to end with no API key.

One OpenAI-compatible server on localhost::

    python3 -I dev_tools/korean_eval/local_models.py --port 8765

``/v1/embeddings`` hashes character n-grams into a fixed-width vector. It knows
nothing about meaning: "매출" and "매출액" land close, "매출" and "revenue" do
not. That is enough to exercise ingest, the vector store and search end to end,
and the scores it produces are not a measure of a real embedding model.

``/v1/chat/completions`` calls no model. It plays a fixed agent: search the
catalog for the question, then submit ``SELECT COUNT(*)`` over the first table
the search showed. A request for JSON gets the emptiest object its schema
allows. The answers mean nothing; the run exercises the API, the worker, the
search, the SQL checks and the database for real and takes no model time, so it
shows what the code around the model costs. Accuracy needs a real model: point
``.env`` at one, as the README here describes.

``/stats`` (GET) reports how many requests each endpoint served and
``/stats/reset`` (POST) clears the counts, which is how the benchmarks here
count embedding calls per question.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import threading
import time
import unicodedata
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DEFAULT_DIMENSIONS = 256
_STATS_LOCK = threading.Lock()
_STATS: dict[str, float] = {}


def _count(key: str, amount: float = 1) -> None:
    with _STATS_LOCK:
        _STATS[key] = _STATS.get(key, 0) + amount


def embed(text: str, dimensions: int = DEFAULT_DIMENSIONS) -> list[float]:
    """*text* as a unit vector of hashed character 1-, 2- and 3-grams."""
    text = unicodedata.normalize("NFC", text).lower()
    vector = [0.0] * dimensions
    for size in (1, 2, 3):
        for start in range(len(text) - size + 1):
            gram = text[start : start + size]
            if gram.isspace():
                continue
            digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
            value = int.from_bytes(digest, "big")
            vector[value % dimensions] += (1.0 if value >> 63 else -1.0) * size
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part if isinstance(part, str) else str(part.get("text", ""))
            for part in content
        )
    return "" if content is None else str(content)


_QUESTION = re.compile(r"QUESTION\n(.+)")
_TABLE = re.compile(r"^TABLE (\S+)", re.MULTILINE)


def _default_for(schema: dict, definitions: dict) -> Any:
    """The emptiest value that fits *schema*: what a model with nothing to say sends."""
    if "$ref" in schema:
        return _default_for(definitions[schema["$ref"].rsplit("/", 1)[-1]], definitions)
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return _default_for(schema[key][0], definitions)
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        properties = schema.get("properties") or {}
        return {
            name: _default_for(properties[name], definitions)
            for name in schema.get("required") or []
            if name in properties
        }
    return {"array": [], "string": "", "boolean": False, "null": None}.get(kind, 0)


def scripted_completion(body: dict) -> dict:
    """The fixed agent's next step, as an assistant message."""
    messages = body.get("messages") or []
    if not body.get("tools"):
        schema = (
            (body.get("response_format") or {}).get("json_schema", {}).get("schema")
        )
        if not schema:
            return {"role": "assistant", "content": ""}
        empty = _default_for(schema, schema.get("$defs") or {})
        return {"role": "assistant", "content": json.dumps(empty)}
    shown = "\n".join(
        _text(m.get("content")) for m in messages if m.get("role") == "tool"
    )
    table = _TABLE.search(shown)
    if table:
        name, arguments = (
            "submit",
            {
                "sql": f"SELECT COUNT(*) AS row_count FROM {table.group(1)}",
                "response": "scripted answer",
                "assumptions": "",
            },
        )
    else:
        asked = "\n".join(
            _text(m.get("content")) for m in messages if m.get("role") == "user"
        )
        question = _QUESTION.search(asked)
        name, arguments = (
            "retrieve",
            {"query": question.group(1) if question else asked[:200]},
        )
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": f"call_{uuid.uuid4().hex[:16]}",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(arguments, ensure_ascii=False),
                },
            }
        ],
    }


def _completion(body: dict, message: dict) -> dict:
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:20]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body.get("model") or "local",
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


class _Handler(BaseHTTPRequestHandler):
    server: "_Server"

    def log_message(self, *_args: Any) -> None:  # quiet
        return

    def _reply(self, status: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.rstrip("/") == "/stats":
            with _STATS_LOCK:
                self._reply(200, dict(_STATS))
        else:
            self._reply(200, {"status": "ok"})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.rstrip("/")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if path == "/stats/reset":
                with _STATS_LOCK:
                    _STATS.clear()
                self._reply(200, {})
            elif path.endswith("/embeddings"):
                self._embeddings(body)
            elif path.endswith("/chat/completions"):
                self._reply(200, self._chat(body))
            else:
                self._reply(404, {"error": {"message": f"no route {self.path}"}})
        except Exception as error:  # noqa: BLE001 — report it to the client
            _count("errors")
            self._reply(500, {"error": {"message": str(error)[:800]}})

    def _chat(self, body: dict) -> dict:
        _count("chat_requests")
        reply = _completion(body, scripted_completion(body))
        if self.server.log is not None:
            message = reply["choices"][0]["message"]
            record = {
                "question": next(
                    (
                        _text(m.get("content"))[:300]
                        for m in body.get("messages") or []
                        if m.get("role") == "user"
                    ),
                    "",
                ),
                "turn": sum(
                    m.get("role") == "assistant" for m in body.get("messages") or []
                ),
                "agent": bool(body.get("tools")),
                "calls": [
                    c["function"]["name"] for c in message.get("tool_calls") or []
                ],
            }
            with _STATS_LOCK, open(self.server.log, "a", encoding="utf-8") as out:
                out.write(json.dumps(record, ensure_ascii=False) + "\n")
        return reply

    def _embeddings(self, body: dict) -> None:
        inputs = body.get("input")
        texts = [inputs] if isinstance(inputs, str) else list(inputs or [])
        dimensions = int(body.get("dimensions") or self.server.dimensions)
        _count("embedding_requests")
        _count("embedding_inputs", len(texts))
        if self.server.embed_delay_s:
            time.sleep(self.server.embed_delay_s)
        self._reply(
            200,
            {
                "object": "list",
                "model": body.get("model") or "local-ngram",
                "data": [
                    {
                        "object": "embedding",
                        "index": index,
                        "embedding": embed(str(text), dimensions),
                    }
                    for index, text in enumerate(texts)
                ],
                "usage": {"prompt_tokens": 0, "total_tokens": 0},
            },
        )


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    dimensions: int
    embed_delay_s: float
    log: str | None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--dimensions", type=int, default=DEFAULT_DIMENSIONS)
    parser.add_argument(
        "--embed-delay-ms",
        type=float,
        default=0.0,
        help="wait this long per embedding request, to stand for a real endpoint",
    )
    parser.add_argument("--log", help="append one JSON line per chat request here")
    args = parser.parse_args()

    server = _Server(("127.0.0.1", args.port), _Handler)
    server.dimensions = args.dimensions
    server.embed_delay_s = args.embed_delay_ms / 1000
    server.log = args.log
    print(f"local models on http://127.0.0.1:{args.port}/v1", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
