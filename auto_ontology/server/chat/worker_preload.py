# SPDX-License-Identifier: Apache-2.0

"""What a chat worker imports, loaded once in the process workers are forked from.

Named in ``set_forkserver_preload`` (see ``worker._context``) and imported
nowhere else: importing it loads nearly the whole agent.

Only imports, and only of modules that build nothing when imported. A
connection, a thread or a client made here would be copied into every worker
in whatever state the fork caught it, and one that failed to build would stay
failed for every worker until the server restarts. So the agent's entry
module, ``retrieval.text_to_sql.main``, is left out: it builds the model
clients as it is imported. What it imports is loaded here instead, and each
worker imports the module itself after it is forked, as it always did.
"""

from __future__ import annotations

import gc
import importlib
import logging

logger = logging.getLogger(__name__)

_MODULES = (
    "auto_ontology.connectors",
    "auto_ontology.infra.feature_flags",
    "auto_ontology.retrieval.text_to_sql.connector_routing",
    "auto_ontology.retrieval.text_to_sql.follow_up",
    "auto_ontology.retrieval.text_to_sql.node_labels",
    "auto_ontology.retrieval.text_to_sql.pipeline",
    "auto_ontology.retrieval.text_to_sql.react.agent",
    "auto_ontology.retrieval.text_to_sql.react.config",
    "auto_ontology.retrieval.text_to_sql.react.prompts",
    "auto_ontology.retrieval.text_to_sql.state",
    "auto_ontology.server.chat.settings_dal",
    "auto_ontology.utils",
    "auto_ontology.utils.llm_invoke",
    # Imported by a worker as it builds its model clients and its connectors:
    # one of the two client libraries, by the model's name, and the vault's.
    # ``openai`` loads most of itself only when a client is made, hence the
    # two subpackages by name.
    "langchain_openai",
    "openai.resources",
    "openai.types",
    "httpcore",
    "langchain_nvidia_ai_endpoints",
    "hvac",
)

for _name in _MODULES:
    try:
        importlib.import_module(_name)
    except Exception:  # noqa: BLE001 - a worker imports it for itself
        # The fork server stops on anything but an ImportError, and then no
        # worker could start at all. A worker forked from here meets the same
        # failure in its own imports and reports it to the pool.
        logger.warning("Could not preload %s for chat workers", _name, exc_info=True)

# What is loaded now is never freed. Out of the collector's reach it is also
# not written to by a collection, so a worker keeps sharing these pages.
gc.collect()
gc.freeze()
