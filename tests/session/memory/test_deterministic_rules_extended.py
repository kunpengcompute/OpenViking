# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

from datetime import datetime

import pytest

from openviking.session.memory import deterministic_rules as rules


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        ("the day before yesterday", "2024-03-04"),
        ("星期一", "2024-03-04"),
        ("上周四", "2024-02-29"),
        ("下周二", "2024-03-12"),
        ("last week", "2024-02-28"),
        ("last Friday", "2024-03-01"),
        ("next Monday", "2024-03-11"),
        ("Monday", "2024-03-11"),
        ("3天前", "2024-03-03"),
        ("2 weeks later", "2024-03-20"),
        ("in 3 days", "2024-03-09"),
        ("2月29日", "2024-02-29"),
        ("May 7, 2023", "2023-05-07"),
        ("7 May 2023", "2023-05-07"),
        ("in June 2023", "2023-06-01"),
        ("31 April 2023", None),
        ("2月30日", None),
    ],
)
def test_date_token_uses_calendar_and_reference_day(token, expected):
    assert rules._resolve_date_token(token, datetime(2024, 3, 6)) == expected


def test_overlapping_tokens_use_full_expression_and_deduplicate_resolved_days():
    text = "The day before yesterday and last Monday meet; on May 7, 2023 we left."
    assert [token.strip() for token in rules._extract_date_tokens(text)] == [
        "The day before yesterday",
        "last Monday",
        "on May 7, 2023",
    ]
    assert rules._resolve_dates_in_text(text, datetime(2024, 3, 6)) == (
        "2024-03-04 and 2024-03-04 meet; 2023-05-07 we left.",
        ["2023-05-07", "2024-03-04"],
    )


def test_relative_dates_without_reference_remain_verbatim():
    assert rules._resolve_dates_in_text("昨天约到2月29日。", None) == ("昨天约到2月29日。", [])


def test_title_forms_replace_bare_surnames_and_keep_other_entities():
    assert rules._merge_title_entities(["张", "王老师", "实验室"], "张总、王老师、陈经理") == [
        "王老师",
        "实验室",
        "陈经理",
        "张总",
    ]


def test_entity_card_preserves_old_lead_and_appends_new_fact_once():
    entity = rules._EntityRecord("alice", "person")
    old = rules._build_entity_content(entity, [])
    assert old == "# alice\n\n对话中提及该实体，相关事实如下。\n"
    new = rules._build_entity_content(entity, ["Alice moved to Bern."])
    merged = rules._merge_entity_content(old, new)
    assert merged == old + "\n## 原始事实\n- Alice moved to Bern.\n"
    assert rules._merge_entity_content(merged, new) == merged
