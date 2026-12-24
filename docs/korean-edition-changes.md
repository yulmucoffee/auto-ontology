<!--
SPDX-License-Identifier: Apache-2.0
-->

# Files changed in the Korean edition

Base: NVIDIA/auto-ontology `a460529d` (2026-12-22). As section 4(b) of the Apache
License 2.0 asks, these are the files this edition modified or added.

## Modified

- `.env.example`
- `.github/CODEOWNERS`
- `.github/ISSUE_TEMPLATE/integration.yml`
- `.github/workflows/dco.yaml`
- `.gitignore`
- `CODE_OF_CONDUCT.md`
- `CONTRIBUTING.md`
- `README.md`
- `SECURITY.md`
- `auto_ontology/catalog/diff.py`
- `auto_ontology/catalog/extract.py`
- `auto_ontology/catalog/normalize.py`
- `auto_ontology/connectors/base.py`
- `auto_ontology/connectors/mysql.py`
- `auto_ontology/connectors/tests/test_mysql.py`
- `auto_ontology/dal/search.py`
- `auto_ontology/pii_detection/detector.py`
- `auto_ontology/pii_detection/rules.py`
- `auto_ontology/retrieval/text_to_sql/agents/sql_unconstructable.py`
- `auto_ontology/retrieval/text_to_sql/main.py`
- `auto_ontology/retrieval/text_to_sql/node_labels.py`
- `auto_ontology/retrieval/text_to_sql/prompts.py`
- `auto_ontology/retrieval/text_to_sql/react/answer_numbers.py`
- `auto_ontology/retrieval/text_to_sql/react/answer_synthesis.py`
- `auto_ontology/retrieval/text_to_sql/react/evidence_conflict.py`
- `auto_ontology/retrieval/text_to_sql/react/loop.py`
- `auto_ontology/retrieval/text_to_sql/react/requirements.py`
- `auto_ontology/retrieval/text_to_sql/visualization/analyze.py`
- `auto_ontology/semantic/date_format.py`
- `auto_ontology/semantic/deterministic.py`
- `auto_ontology/semantic/embed.py`
- `auto_ontology/semantic/fk_suggester.py`
- `auto_ontology/semantic/models.py`
- `auto_ontology/semantic/pipeline.py`
- `auto_ontology/semantic/sql_attribute_extractor.py`
- `auto_ontology/semantic/sql_attribute_suggester.py`
- `auto_ontology/semantic/term_extractor.py`
- `auto_ontology/semantic/tests/test_date_format.py`
- `auto_ontology/semantic/tests/test_visit_enter.py`
- `auto_ontology/semantic/visit_enter.py`
- `auto_ontology/server/chat/helpers.py`
- `auto_ontology/server/chat/router.py`
- `auto_ontology/server/sql_attributes/description_suggester.py`
- `auto_ontology/utils/embedding.py`
- `auto_ontology/utils/llm_invoke.py`
- `auto_ontology/utils/sample_values.py`
- `auto_ontology/utils/tests/test_embedding.py`
- `auto_ontology/utils/tests/test_llm_invoke.py`
- `docker-compose.yml`
- `frontend/Dockerfile`
- `frontend/app/globals.css`
- `frontend/app/layout.tsx`
- `frontend/components/ResultChart/scale.ts`
- `frontend/next.config.ts`
- `frontend/package.json`

## Removed

Workflows that publish NVIDIA images, charts and docs.

- `.github/workflows/publish-api-docs.yml`
- `.github/workflows/release-all.yml`
- `.github/workflows/release-docker.yml`
- `.github/workflows/release-helm.yml`
- `.github/workflows/request-nvskills-ci.yml`
- `.github/workflows/staging-publish-chart.yml`
- `.github/workflows/staging-publish-frontend.yml`
- `.github/workflows/staging-publish-image.yml`
- `.github/workflows/staging-publish-mcp.yml`

## Added

- `.github/ISSUE_TEMPLATE/bug.yml`
- `.github/ISSUE_TEMPLATE/config.yml`
- `.github/ISSUE_TEMPLATE/idea.yml`
- `.github/pull_request_template.md`
- `README.ko.md`
- `auto_ontology/catalog/common_codes.py`
- `auto_ontology/catalog/tests/test_common_codes.py`
- `auto_ontology/dal/tests/test_search_korean.py`
- `auto_ontology/pii_detection/korean_rules.py`
- `auto_ontology/pii_detection/tests/test_korean_rules.py`
- `auto_ontology/retrieval/language_directives.py`
- `auto_ontology/retrieval/text_to_sql/tests/test_korean_mode.py`
- `auto_ontology/semantic/korean.py`
- `auto_ontology/semantic/tests/test_korean_compile.py`
- `auto_ontology/semantic/tests/test_korean_mode.py`
- `auto_ontology/utils/korean_text.py`
- `auto_ontology/utils/language.py`
- `auto_ontology/utils/tests/test_korean_text.py`
- `dev_tools/korean_eval/README.md`
- `dev_tools/korean_eval/bakeoff.sh`
- `dev_tools/korean_eval/check_llm.py`
- `dev_tools/korean_eval/expectations.py`
- `dev_tools/korean_eval/generate_fixture.py`
- `dev_tools/korean_eval/pipeline.py`
- `dev_tools/korean_eval/questions.py`
- `dev_tools/korean_eval/run_eval.py`
- `dev_tools/korean_eval/run_once.sh`
- `docs/korean-edition-changes.md`
- `frontend/i18n/check.mjs`
- `frontend/i18n/ko.json`
- `frontend/i18n/loader.mjs`
- `frontend/i18n/localize.mjs`
- `frontend/i18n/localize.test.ts`
