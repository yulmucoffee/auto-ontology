# SPDX-License-Identifier: Apache-2.0

"""``AUTO_ONTOLOGY_LANGUAGE=ko`` across the question-answering steps, without a model.

Each test runs the same call in English and Korean mode: English must look
exactly as upstream ships it, Korean must carry the Korean behaviour.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from langchain_core.messages import AIMessage

from auto_ontology.retrieval import language_directives as ld
from auto_ontology.retrieval.text_to_sql.node_labels import (
    KOREAN_NODE_LABELS,
    NODE_LABELS,
    node_label,
)
from auto_ontology.retrieval.text_to_sql.prompts import (
    create_follow_up_resolution_prompt,
)
from auto_ontology.retrieval.text_to_sql.react import agent, loop
from auto_ontology.retrieval.text_to_sql.react import run_sql as run_sql_module
from auto_ontology.retrieval.text_to_sql.react.answer_numbers import (
    contradicted_numbers,
)
from auto_ontology.retrieval.text_to_sql.react.answer_synthesis import (
    deterministic_answer,
)
from auto_ontology.retrieval.text_to_sql.react.context import ToolContext
from auto_ontology.retrieval.text_to_sql.tests.react_fakes import (
    SHOP_CATALOG,
    SHOP_SCRIPT,
    FakeCatalog,
    ScriptedModel,
    SQLiteConnector,
    call,
    show_shop_tables,
)


@pytest.fixture
def korean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")


@pytest.fixture
def english(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUTO_ONTOLOGY_LANGUAGE", raising=False)


class _ToolRecorder(ScriptedModel):
    """A scripted model that also keeps the tool schemas it was given."""

    def __init__(self, replies: list[AIMessage | Exception]):
        super().__init__(replies)
        self.tools: list[dict] = []

    def bind_tools(self, tools: list[dict]) -> _ToolRecorder:
        self.tools = tools
        super().bind_tools(tools)
        return self


def _run(monkeypatch: pytest.MonkeyPatch) -> tuple[str, dict[str, str]]:
    """One submitted question: the system prompt and the tool texts it was sent."""
    catalog = FakeCatalog(SHOP_CATALOG)
    monkeypatch.setattr(run_sql_module, "catalog_for", lambda *_: catalog)
    monkeypatch.setattr(loop, "retrieve", lambda *_a, **_k: "TABLE orders")
    ctx = show_shop_tables(ToolContext(connectors=[SQLiteConnector(SHOP_SCRIPT)]))
    submit = call(
        "submit", "1", sql="SELECT COUNT(*) FROM orders", response="주문은 4건입니다."
    )
    model = _ToolRecorder([AIMessage(content="", tool_calls=[submit])])
    loop.run_episode(model, ctx, "주문은 몇 건인가요?")
    responses = {
        tool["function"]["name"]: properties["response"]["description"]
        for tool in model.tools
        if "response"
        in (properties := tool["function"]["parameters"].get("properties", {}))
    }
    return model.seen[0][0].content, responses


# --- directives ---------------------------------------------------------------


def test_directives_are_empty_in_english(english: None) -> None:
    assert ld.answer_language_directive() == ""
    assert ld.agent_language_directive() == ""
    assert ld.rewrite_language_directive() == ""
    assert ld.prose_reply_directive() == ""
    assert ld.chart_language_directive() == ""
    assert ld.localized("en", "ko") == "en"
    tools = [{"function": {"name": "submit"}}]
    assert ld.localize_tools(tools) is tools


def test_unknown_language_falls_back_to_english(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "xx")
    assert ld.agent_language_directive() == ""


def test_agent_directive_dates_the_question(korean: None) -> None:
    text = ld.agent_language_directive(date(2026, 12, 23))
    assert "Today's date is 2026-12-23" in text
    assert text.endswith(ld.answer_language_directive())


def test_agent_directive_keeps_the_period_off_the_databases_clock(korean: None) -> None:
    """The date above is Korea's; ``CURRENT_DATE`` is the database server's."""
    text = ld.agent_language_directive(date(2026, 12, 23))
    assert "as date literals" in text
    assert "rather than reading the day from the database (CURRENT_DATE" in text
    # Oracle writes them DATE '2024-05-01': no one spelling is given.
    assert "'20" not in text


# 00:30 on New Year's Day in Seoul, 15:30 the day before on a UTC server.
_NEW_YEAR_IN_SEOUL = datetime(2026, 12, 31, 15, 30, tzinfo=timezone.utc)


def test_today_is_read_in_korea_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUTO_ONTOLOGY_TIMEZONE", raising=False)
    assert ld.local_today(_NEW_YEAR_IN_SEOUL) == date(2027, 1, 1)


def test_today_follows_the_configured_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTO_ONTOLOGY_TIMEZONE", "America/New_York")
    assert ld.local_today(_NEW_YEAR_IN_SEOUL) == date(2026, 12, 31)


@pytest.mark.parametrize("zone", ["Mars/Olympus", "/etc/passwd", "Asia"])
def test_an_unknown_zone_falls_back_to_the_servers_date(
    monkeypatch: pytest.MonkeyPatch, zone: str
) -> None:
    monkeypatch.setenv("AUTO_ONTOLOGY_TIMEZONE", zone)
    assert ld.local_today(_NEW_YEAR_IN_SEOUL) == _NEW_YEAR_IN_SEOUL.astimezone().date()
    assert ld.local_today() == date.today()


def test_an_unknown_zone_is_reported_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ld._zone.cache_clear()
    monkeypatch.setenv("AUTO_ONTOLOGY_TIMEZONE", "Mars/Phobos")

    with caplog.at_level("WARNING", logger=ld.__name__):
        for _ in range(3):
            ld.local_today()

    assert [record.args for record in caplog.records] == [("Mars/Phobos",)]


def test_follow_up_prompt(english: None, monkeypatch: pytest.MonkeyPatch) -> None:
    kwargs = {"question": "작년은?", "conversation_history": "Q: 올해 매출은?"}
    english_prompt = create_follow_up_resolution_prompt(**kwargs)
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    korean_prompt = create_follow_up_resolution_prompt(**kwargs)
    block = ld.rewrite_language_directive()
    assert block in korean_prompt
    assert korean_prompt.replace(block, "") == english_prompt


# --- the agent ----------------------------------------------------------------


def test_agent_prompt_and_tools(english: None, monkeypatch: pytest.MonkeyPatch) -> None:
    english_prompt, english_tools = _run(monkeypatch)
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    korean_prompt, korean_tools = _run(monkeypatch)

    block = ld.agent_language_directive()
    assert block in korean_prompt
    assert korean_prompt.replace(block, "") == english_prompt

    assert "plain-English" in english_tools["submit"]
    assert "plain-English" not in korean_tools["submit"]
    assert "한국어" in korean_tools["submit"]


def test_agent_directive_covers_shared_names_and_single_answers(korean: None) -> None:
    text = ld.agent_language_directive()
    assert "GROUP BY their key together with the name" in text
    assert "LIMIT 1, with OFFSET" in text


def test_a_prose_answer_is_told_to_submit(
    english: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = FakeCatalog(SHOP_CATALOG)
    monkeypatch.setattr(run_sql_module, "catalog_for", lambda *_: catalog)

    def nudge() -> str:
        ctx = show_shop_tables(ToolContext(connectors=[SQLiteConnector(SHOP_SCRIPT)]))
        submit = call(
            "submit", "1", sql="SELECT COUNT(*) FROM orders", response="4건입니다."
        )
        model = ScriptedModel(
            [
                AIMessage(content="주문은 4건입니다."),
                AIMessage(content="", tool_calls=[submit]),
            ]
        )
        result = loop.run_episode(model, ctx, "주문은 몇 건인가요?")
        assert result.submission is not None
        return [t["content"] for t in result.trajectory if t["role"] == "human"][-1]

    english_nudge = nudge()
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    assert nudge() == english_nudge + ld.prose_reply_directive()


def test_localizing_tools_leaves_the_shared_schema_alone(korean: None) -> None:
    tools = [
        {
            "function": {
                "name": "submit",
                "parameters": {
                    "properties": {"response": {"description": "plain-English text"}}
                },
            }
        }
    ]
    ld.localize_tools(tools)
    response = tools[0]["function"]["parameters"]["properties"]["response"]
    assert response["description"] == "plain-English text"


# --- answers ------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        "매출은 1억 2,345만 원입니다.",
        "매출은 약 1.2억 원입니다.",
        "매출은 123,450,000원입니다.",
    ],
)
def test_korean_amounts_are_not_held_against_the_rows(
    korean: None, answer: str
) -> None:
    assert contradicted_numbers(answer, [{"매출": 123_450_000}]) == []


def test_a_wrong_plain_number_is_still_caught(korean: None) -> None:
    assert contradicted_numbers("매출은 587건입니다.", [{"건수": 17999}]) == ["587"]


def test_numbers_touching_hangul_that_are_not_measures(korean: None) -> None:
    rows = [{"건수": 17999}]
    assert contradicted_numbers("2026년 11월 25일 기준 상위 20개입니다.", rows) == []
    assert contradicted_numbers("300건 이상만 셌습니다.", rows, "300건 이상은?") == []
    assert contradicted_numbers("총17,999건은 전체의 45%입니다.", rows) == []


@pytest.mark.parametrize(
    "word", ["결제", "실제", "어제", "이제", "문제", "공제", "과제", "규제"]
)
def test_a_word_ending_in_je_does_not_hide_the_number_after_it(
    monkeypatch: pytest.MonkeyPatch, word: str
) -> None:
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    assert contradicted_numbers(f"{word} 587건입니다.", [{"건수": 17999}]) == ["587"]


def test_ordinals_dates_and_month_lists_stay_unchecked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    rows = [{"건수": 17999}]
    for answer in ("제20공장입니다.", "(제 20조)", "2024.12월 기준", "1,2월 합계"):
        assert contradicted_numbers(answer, rows) == [], answer


def test_an_ordinal_after_a_name_stays_unchecked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    rows = [{"공장": "천안제20공장", "매출": 500_000_000}]
    for answer in (
        "천안제20공장이 5억 원으로 가장 많습니다.",
        "김해제20공장이 5억 원으로 가장 많습니다.",
        "인천제2터미널이 5억 원으로 가장 많습니다.",
        "어제 20공장이 5억 원으로 가장 많습니다.",
    ):
        assert contradicted_numbers(answer, rows) == [], answer
    assert contradicted_numbers("결제 587차례입니다.", rows) == ["587"]


def test_the_period_asked_about_is_not_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    for period in ("지난 365일 동안", "지난 365일", "365일 동안", "1년(365일) 기준"):
        found = contradicted_numbers(
            f"{period} 주문은 17,999건입니다.",
            [{"건수": 17999}],
            "지난 1년 주문은 몇 건이야?",
            "SELECT count(*) FROM o WHERE d >= current_date - INTERVAL '1 year'",
            "최근 1년(365일) 기준으로 집계합니다.",
        )
        assert found == [], period


def test_a_long_day_count_is_read_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """It was cut to "1,8", which no row holds, so a right answer was rewritten."""
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    assert contradicted_numbers("총 1,845일입니다.", [{"일수": 1845}]) == []
    assert contradicted_numbers("총 1,845일입니다.", [{"일수": 33}]) == ["1,845"]


def test_amounts_in_thousand_won_are_not_checked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    rows = [{"매출": 5_000_000}]
    assert contradicted_numbers("매출은 5,000천원입니다.", rows) == []
    assert contradicted_numbers("매출은 5,000천 원입니다.", rows) == []


def test_fallback_answers(english: None, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [{"고객": "가"}, {"고객": "나"}]
    assert deterministic_answer([]) == "The executed query returned no matching rows."
    assert deterministic_answer(rows).startswith("The executed query returned 2 rows")
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    assert deterministic_answer([]) == "조건에 맞는 행이 없습니다."
    assert deterministic_answer(rows).startswith("조회 결과 2개 행")


def test_node_labels(english: None, monkeypatch: pytest.MonkeyPatch) -> None:
    assert set(KOREAN_NODE_LABELS) == set(NODE_LABELS)
    assert node_label("format_and_respond") == NODE_LABELS["format_and_respond"]
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    assert node_label("format_and_respond") == KOREAN_NODE_LABELS["format_and_respond"]
    assert node_label("something_new") == "something_new"


def test_fixed_answers_follow_the_language(
    english: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    for text in agent._KOREAN:
        assert agent._fixed(text) == text
    monkeypatch.setenv("AUTO_ONTOLOGY_LANGUAGE", "ko")
    assert agent._fixed(agent._UNANSWERED).startswith("찾은 데이터로는")
    assert agent._fixed(agent._NO_ASSUMPTIONS).startswith("질문에 적힌 내용")
    assert agent._fixed(agent._SNAPSHOT).startswith("이 SQL은")
    assert agent._fixed(agent._RESULT_ONLY) == "쿼리 결과입니다."
