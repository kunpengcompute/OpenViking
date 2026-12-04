# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

from datetime import datetime

import pytest

from openviking.session.memory import atomic_facts, fact_records


@pytest.fixture(autouse=True)
def without_nlp(monkeypatch):
    monkeypatch.setattr(fact_records, "_parse", lambda _: None)
    monkeypatch.setattr(atomic_facts, "_parse", lambda _: None)


def test_quantity_facts_distinguish_total_and_increment_with_local_context():
    ts = datetime(2024, 5, 10)
    first = "I completed four reports since April."
    second = "Yesterday I completed 2.5 more reports."
    rows = atomic_facts.select_user_facts(f"{first} {second}", "turn-9", ts, "Maya")

    assert [row["quantity"] for row in rows] == [
        {"value": 4, "object": "reports", "status": "total"},
        {"value": 2.5, "object": "reports", "status": "increment"},
    ]
    assert [row["scope"] for row in rows] == ["since April", None]
    assert [row["context"] for row in rows] == ["", first]
    assert rows[1]["time_expression"] == "Yesterday"
    assert rows[1]["fact"]["time"] == "2024-05-09"
    assert rows[1]["fact"]["recorded_at"] == "2024-05-10T00:00:00"
    assert rows[1]["fact"]["source_quotes"] == {"turn-9": second}


def test_quantity_can_get_object_from_preceding_count():
    rows = atomic_facts.select_user_facts("For my dashboard: essay count of 12.", "turn-7", None)

    assert [row["quantity"] for row in rows] == [
        {"value": 12, "object": "essay count", "status": "total"}
    ]


def test_nonpersonal_and_low_information_user_clauses_are_excluded():
    rows = atomic_facts.select_user_facts(
        "I need help. I like your advice. The weather is clear. I own three bikes.",
        "turn-2",
        None,
    )

    assert [row["content"] for row in rows] == ["I own three bikes."]
    assert rows[0]["quantity"] == {"value": 3, "object": "bikes", "status": "observation"}


def test_numbered_suggestions_use_verbatim_reply_and_retain_request():
    request = "Can you suggest two names?"
    reply = "1) **Cedar** — a tree\n2) **Juno** — a goddess\n3) X — too short"

    rows = atomic_facts.select_assistant_facts(reply, request, "turn-3", None)

    assert [row["label"] for row in rows] == ["Cedar", "Juno"]
    assert rows[0]["fact"]["speaker"] == "assistant"
    assert rows[0]["fact"]["source_quotes"] == {"turn-3": "1) **Cedar** — a tree"}
    assert rows[1]["content"] == "Assistant suggested: Juno. User asked: Can you suggest two names?"


def test_titled_example_fallback_does_not_keep_a_single_list_item():
    request = "Can you provide an example?"
    reply = '1) Cedar\nA classic example is the book "The Hobbit".'
    rows = atomic_facts.select_assistant_facts(reply, request, "turn-4", None)

    assert len(rows) == 1
    assert rows[0]["label"] is None
    assert rows[0]["fact"]["source_quotes"] == {
        "turn-4": 'A classic example is the book "The Hobbit".'
    }
