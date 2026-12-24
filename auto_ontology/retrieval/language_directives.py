# SPDX-License-Identifier: Apache-2.0

"""Prompt add-ons and fixed texts for answering in the configured language.

The upstream prompts are English and stay that way. In Korean mode a prompt
gets one of these blocks appended, which keeps every English prompt
byte-identical and the Korean behaviour in one file. Every function returns
``""`` or its input unless :func:`auto_ontology.utils.language.is_korean` is
true, so call sites can use them unconditionally.

The answer block says that it overrides earlier language instructions: the
``submit`` tool asks for "plain-English sentences", and that description is
also reworded by :func:`localize_tools`, because a tool schema tends to win
against the system prompt.
"""

from __future__ import annotations

import copy
import functools
import logging
import os
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from auto_ontology.utils.language import is_korean

logger = logging.getLogger(__name__)

#: Where "today" is read in Korean mode unless ``AUTO_ONTOLOGY_TIMEZONE`` names
#: another IANA zone.
_DEFAULT_TIMEZONE = "Asia/Seoul"

_ANSWER_LANGUAGE_KO = """

## Answer language
The user works in Korean. Write every user-facing natural-language field \
(`response`, `assumptions`, and any question or explanation shown to the user) \
in Korean (한국어), even where an instruction or a field description elsewhere \
asks for English. When naming a table or column in that text, use its Korean \
description rather than the raw identifier, unless the user asked which table or \
column holds something. Everything that is code stays as you would otherwise \
write it: SQL keywords, table and column names, column aliases (keep them ASCII \
snake_case), and literal values. Translate none of it."""

_AGENT_KO = """

## Korean questions and data
Today's date is {today}. Resolve relative periods (지난달, 이번 주, 올해, 작년, \
전월) against it, as calendar periods: 지난달 is the whole previous month, not \
the last 30 days. Write the dates you arrive at into the SQL as date literals, \
in the form this database takes them, rather than reading the day from the \
database (CURRENT_DATE, NOW(), SYSDATE): its clock may be in another time zone, \
and on another day.

Search with nouns in dictionary form: drop the particles and endings attached \
to them (매출액은 → 매출액, 고객별 → 고객). Keep Latin-script terms and codes as \
written.

A column description containing "공통코드 <group>: 01=…, 02=…" lists what each \
stored code means: filter on the code, not on the label.

A stored Korean value often differs from the question's wording. When a name \
filter finds nothing, look at the stored values with run_sql before you conclude \
there are none, and try in this order:
- spacing: LIKE with % between the words ('%이천%물류%센터%' for 이천물류센터);
- company forms: the same company may be stored with or without (주), ㈜, \
주식회사, (유) or 유한회사, before or after the name;
- the distinctive part alone: '%강남%' for 강남점.
Then filter on the exact stored value. Dates are often text or integers such as \
20240105 or 2024.01.05: compare in the format the column's description or \
samples show.

Korean amounts count in 만 (10,000) and 억 (100,000,000): 3만원 is 30000, 1억 원 \
is 100000000. 이상 and 이하 include the bound, 초과 and 미만 exclude it.

People and companies often share a name (동명이인, 같은 상호). When you total or \
rank them, GROUP BY their key together with the name, and SELECT the name \
without the key. This is the one case where the key belongs in GROUP BY.

When the question asks for one item (제일 많은 …은?, 가장 높은 …은 어디?, 두 번째로 \
많은 …은?), the final query returns that one row alone (LIMIT 1, with OFFSET for \
an Nth place). Check the runners-up with run_sql, not in the final query."""

_PROSE_REPLY_KO = """

A reply without a tool call never reaches the user. If you already have the \
answer, call submit now with the query that produced it in `sql` and your \
Korean answer in `response`."""

_REWRITE_LANGUAGE_KO = """

The question is in Korean. Write the standalone question in Korean, in the \
user's own wording. Do not translate it. Korean follow-ups often omit the \
subject or start with 그럼, 그중, 그거, 거기서 or 아까; those depend on prior \
context."""


def answer_language_directive() -> str:
    """Block for prompts that write text the user reads."""
    return _ANSWER_LANGUAGE_KO if is_korean() else ""


@functools.lru_cache(maxsize=8)
def _zone(name: str) -> ZoneInfo | None:
    """The zone called *name*, or ``None`` -- said once -- when it cannot be read.

    Remembered, so that a mistyped name is reported once and not ahead of
    every question.
    """
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        logger.warning(
            "Time zone %r cannot be loaded. Check AUTO_ONTOLOGY_TIMEZONE if it "
            "is set (an IANA name such as Asia/Seoul is expected), and that "
            "zone data is installed (the tzdata package). Dates in questions "
            "are resolved against the server's own date instead.",
            name,
        )
        return None


def local_today(now: datetime | None = None) -> date:
    """Today's date where the users are, which is not where the server's clock is.

    A container runs on UTC unless told otherwise, so its own date is still
    yesterday until 09:00 in Korea: a question asked at 08:30 on the 1st had
    지난달 resolved against the last day of the month before. *now* is an
    aware time to read instead of the clock.

    The zone data comes with the ``tzdata`` package pandas depends on, so the
    default resolves on an image that ships no zone files of its own.
    """
    name = os.environ.get("AUTO_ONTOLOGY_TIMEZONE", "").strip() or _DEFAULT_TIMEZONE
    zone = _zone(name)
    if zone is None:
        return date.today() if now is None else now.astimezone().date()
    return (now or datetime.now(timezone.utc)).astimezone(zone).date()


def agent_language_directive(today: date | None = None) -> str:
    """Block for the ReAct agent: Korean questions and data, then the answer."""
    if not is_korean():
        return ""
    day = today or local_today()
    return _AGENT_KO.format(today=f"{day:%Y-%m-%d}") + _ANSWER_LANGUAGE_KO


def prose_reply_directive() -> str:
    """Added to the reminder sent when the agent answers without calling a tool."""
    return _PROSE_REPLY_KO if is_korean() else ""


def rewrite_language_directive() -> str:
    """Block for prompts that rewrite the user's question."""
    return _REWRITE_LANGUAGE_KO if is_korean() else ""


def chart_language_directive() -> str:
    """Line for the prompt that proposes a chart."""
    return "- Write the title in Korean (한국어).\n" if is_korean() else ""


def localize_tools(tools: list[dict]) -> list[dict]:
    """*tools* asking for Korean where they ask for English; same list in English."""
    if not is_korean():
        return tools
    localized = copy.deepcopy(tools)
    for tool in localized:
        properties = tool["function"].get("parameters", {}).get("properties", {})
        response = properties.get("response")
        if response and "description" in response:
            response["description"] = (
                response["description"].replace("plain-English", "plain Korean")
                + " Write it in Korean (한국어)."
            )
    return localized


def localized(english: str, korean: str) -> str:
    """The fixed user-facing text for the deployment language."""
    return korean if is_korean() else english


__all__ = [
    "agent_language_directive",
    "answer_language_directive",
    "chart_language_directive",
    "local_today",
    "localize_tools",
    "localized",
    "prose_reply_directive",
    "rewrite_language_directive",
]
