# SPDX-License-Identifier: Apache-2.0

"""A driver nobody connects with is not loaded by importing the connectors."""

import subprocess
import sys

import snowflake.connector

from auto_ontology.connectors import snowflake as snowflake_module


def test_the_snowflake_driver_loads_with_the_first_connection_to_it() -> None:
    # In a process of its own: this one has loaded the driver already.
    code = (
        "import sys, auto_ontology.connectors.registry\n"
        "from auto_ontology.connectors.snowflake import SnowflakeDatabase\n"
        "print('snowflake.connector' in sys.modules)\n"
        "SnowflakeDatabase('snowflake://u:p@account?warehouse=WH&database=DB')\n"
        "print('snowflake.connector' in sys.modules)"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=300,
        check=True,
    )
    # Not by importing the connectors; by building one, before any query.
    assert done.stdout.split()[-2:] == ["False", "True"]


def test_the_driver_is_reached_through_the_module_as_before() -> None:
    assert snowflake_module.snowflake.connector is snowflake.connector
    assert (
        snowflake_module.snowflake.connector.errors.Error
        is snowflake.connector.errors.Error
    )
