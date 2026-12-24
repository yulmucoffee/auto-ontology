---
name: verify
description: Verify a backend change end to end with the real server, a real Postgres and no API key or Docker. Use before calling any change to chat, search, ingest, compile or the vector store done.
---

<!--
SPDX-License-Identifier: Apache-2.0
-->

# Verify a backend change end to end

Unit tests do not show that a question still gets answered. Run the real API
against a real Postgres, with `dev_tools/korean_eval/local_models.py` standing
in for the model endpoints. Measure before the change and again after it.

## Setup (once per machine)

Needs Postgres 16+ with pgvector 0.8+ and a superuser role; no Docker, no key.

```bash
uv sync --extra kumo
createdb ao_e2e; createdb korean_smb; createdb gsf_test   # app store, fixture, unit tests
python3 -I dev_tools/korean_eval/generate_fixture.py
psql -q -d korean_smb -f dev_tools/korean_eval/build/korean_smb_postgres.sql
```

`.env` (git-ignored), with your own Postgres user and password:

```dotenv
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_USER=...
POSTGRES_PASSWORD=...
POSTGRES_DATABASE=ao_e2e
CONNECTION_STRINGS=postgresql://USER:PASSWORD@localhost:5432/korean_smb
AUTH_SECRET=any-local-string-of-32-characters-or-more
AUTO_ONTOLOGY_LANGUAGE=ko
LLM_OPENAI_COMPATIBLE=1
LLM_STRUCTURED_OUTPUT_METHOD=json_schema
DEFAULT_MODELS_ENDPOINT=http://127.0.0.1:8765/v1
DEFAULT_MODELS_API_KEY=local
DEFAULT_MODELS_MODEL=local
EMBED_ENDPOINT=http://127.0.0.1:8765/v1
EMBED_API_KEY=local
EMBED_MODEL=local-ngram
EMBED_DIMENSIONS=256
```

```bash
uv run --no-sync alembic upgrade head
psql -q -d ao_e2e -f dev_tools/korean_eval/frontend_tables.sql   # what `prisma db push` creates
export KOREAN_EVAL_PSQL="psql postgresql://USER:PASSWORD@localhost:5432/korean_smb"
python3 -I dev_tools/korean_eval/run_eval.py gold
```

## Run

```bash
python3 -I dev_tools/korean_eval/local_models.py --port 8765 &
uv run --no-sync python dev_tools/korean_eval/pipeline.py ingest --reset
uv run --no-sync python dev_tools/korean_eval/pipeline.py compile
uv run --no-sync python -m auto_ontology.server &          # restart after every code change
export AUTH_SECRET=...                                      # the value in .env
python3 -I dev_tools/korean_eval/run_eval.py ask --target-db korean_smb --jobs 4 --force
python3 -I dev_tools/korean_eval/run_eval.py score         # build/report.md
```

Pass: `build/report.md` says `No SQL, or SQL that failed to run: 0/50`. The
stand-in model searches once and submits a row count, so **its accuracy is 0 by
design**; what the run proves is the path around the model (API, worker,
search, SQL checks, stream). The report's time line is the code's own cost per
question (about 0.2 s), and `over 2s` counts the questions that waited for a
worker to start. `curl localhost:8765/stats` counts the model requests: two
chat and one embedding request per question.

For accuracy, point `DEFAULT_MODELS_*` and `EMBED_*` at real models (see
`dev_tools/korean_eval/README.md`), ingest and compile again, and compare the
score with the same model before the change.

## Narrower checks

| Change | Check |
|---|---|
| Search (`retrieve`, embeddings) | `uv run --no-sync python dev_tools/korean_eval/bench_retrieve.py --out before.json`, change, then `--out after.json --compare before.json`: time, embedding requests per search, and every search whose text changed |
| Vector store filters or index | `uv run --no-sync python dev_tools/korean_eval/bench_filtered_search.py --dimensions <your model's width>`: rows returned, recall and empty searches against an exact scan on a 40,000-row catalog (`--plain-scan` is the index's default behaviour). Measure at the real width: an index setting that helps at 256 moved searches onto a table scan at 1024 |
| Chat workers, concurrency | `ask --jobs 4` against a freshly started server: `over 2s` in the report, with `CHAT_WARM_WORKERS` at 1, 2 and 4, and with `CHAT_WORKER_START=spawn` (how workers start off Linux) |
| Memory (imports, worker start) | `dev_tools/korean_eval/server_memory.sh` on the freshly started server and again after `ask --jobs 4`: `total pss`, and a worker's `private`. Compare before and after with nothing else running: the total moves with other Python processes on the machine |

## Unit tests without Docker

`dev_tools/run_tests.sh` needs Docker. Without it:

```bash
export POSTGRES_USER=... POSTGRES_PASSWORD=... POSTGRES_HOST=localhost POSTGRES_PORT=5432 POSTGRES_DATABASE=gsf_test
uv run --no-sync alembic upgrade head
uv run --no-sync pytest -p no:cacheprovider auto_ontology dev_tools -q
```

Move `.env` aside first: the tests read it, and the settings above (Korean
mode, 256-wide embeddings) fail about forty tests that assume the defaults.
