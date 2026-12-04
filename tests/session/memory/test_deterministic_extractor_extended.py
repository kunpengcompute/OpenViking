# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

from datetime import datetime

import pytest

from openviking.message import Message
from openviking.message.part import TextPart
from openviking.session.memory import deterministic_extractor as extraction
from openviking.session.memory.memory_updater import ExtractContext
from tests.session.memory import test_deterministic_extractor as existing

setup_extractor = existing.setup_extractor


@pytest.mark.asyncio
async def test_assistant_event_requires_preceding_user_and_retains_own_source(setup_extractor):
    early = existing.message("[林]: 我去了北京旅游。", id="early", role="assistant")
    prompt = existing.message("你最近怎么样？", id="prompt")
    reply = existing.message("[林]: 我昨天去了成都旅游。", id="reply", role="assistant")

    result, _ = await existing.extract(setup_extractor, [early, prompt, reply], {"events"})

    assert result.errors == []
    (event,) = result.upsert_operations
    assert event.memory_fields["ranges"] == "1-2"
    (fact,) = event.memory_fields["fact_records"]
    assert fact["source_quotes"] == {"reply": "我昨天去了成都旅游。"}
    assert fact["subject"] == "林"
    assert fact["time"] == "2023-05-07"


@pytest.mark.asyncio
async def test_relation_attached_only_to_owner_card(setup_extractor):
    messages = [
        existing.message("[陈晨]: 我的儿子叫小明。", id="parent"),
        existing.message("[小明]: 我们昨天去见了陈晨。", id="child"),
    ]

    result, _ = await existing.extract(setup_extractor, messages, {"entities"})

    assert result.errors == []
    cards = {op.uris[0].rsplit("/", 1)[-1]: op.memory_fields for op in result.upsert_operations}
    assert "## 关系\n- 与小明：has_son" in cards["陈晨.md"]["content"]
    assert "## 关系" not in cards["小明.md"]["content"]


@pytest.mark.asyncio
async def test_event_limits_cap_each_message_then_batch(setup_extractor):
    registry, ctx, fs = setup_extractor
    extractor = extraction.DeterministicMemoryExtractor(
        registry, fs, max_events_per_message=1, max_events_per_batch=2
    )
    messages = [
        existing.message("[陈晨]: 我去了北京旅游。我去了杭州旅游。", id="first"),
        existing.message("[陈晨]: 我去了成都旅游。", id="second"),
        existing.message("[陈晨]: 我去了南京旅游。", id="third"),
    ]
    context = ExtractContext(messages)
    result = await extractor.extract(context.messages, ctx, {"events"}, context)

    assert result.errors == []
    assert [
        op.memory_fields["fact_records"][0]["source_quotes"] for op in result.upsert_operations
    ] == [
        {"first": "我去了北京旅游。"},
        {"second": "我去了成都旅游。"},
    ]


@pytest.mark.parametrize(
    ("timestamp", "expected"),
    [(None, None), ("invalid", None), (datetime(2024, 1, 2), datetime(2024, 1, 2))],
)
def test_prepare_preserves_only_valid_timestamp_and_conversation_roles(
    setup_extractor, timestamp, expected
):
    registry, _, fs = setup_extractor
    extractor = extraction.DeterministicMemoryExtractor(registry, fs)
    messages = [
        Message(id="system", role="system", parts=[TextPart("Instructions")]),
        Message(id="empty", role="assistant", parts=[]),
        Message(id="user", role="user", parts=[TextPart("[Maya]: Hello")], created_at=timestamp),
    ]

    (prepared,) = extractor._prepare_messages(messages)

    assert (prepared.index, prepared.speaker, prepared.ts) == (2, "Maya", expected)


def test_entity_hits_keep_code_and_quantity_without_ner(setup_extractor):
    registry, _, fs = setup_extractor
    extractor = extraction.DeterministicMemoryExtractor(registry, fs)
    messages = [existing.message("Update service.py and retest service.py. CPU rose by 5%.")]
    prepared = extractor._prepare_messages(messages)

    assert [
        (hit.text, hit.category, hit.msg_index, hit.signals)
        for hit in extractor._collect_entity_hits(prepared)
    ] == [
        ("service.py", "code", 0, {"regex"}),
        ("5%", "quantity", 0, {"regex"}),
    ]


@pytest.mark.parametrize(
    ("verb", "tag", "has_aux", "expected"),
    [
        ("moved", "VBD", False, True),
        ("move", "VBP", False, False),
        ("moved", "VBN", True, True),
    ],
)
def test_english_event_requires_past_or_perfect_action(monkeypatch, verb, tag, has_aux, expected):
    Doc = pytest.importorskip("spacy.tokens").Doc
    Vocab = pytest.importorskip("spacy.vocab").Vocab
    words = ["I", "have", verb, "to", "Bern"] if has_aux else ["I", verb, "to", "Bern"]
    root = words.index(verb)
    doc = Doc(
        Vocab(),
        words=words,
        heads=[root] * (len(words) - 1) + [root + 1],
        deps=["nsubj"] + (["aux"] if has_aux else []) + ["ROOT", "prep", "pobj"],
        tags=["PRP"] + (["VBP"] if has_aux else []) + [tag, "IN", "NNP"],
        lemmas=["I"] + (["have"] if has_aux else []) + ["move", "to", "Bern"],
    )
    quote = " ".join(words)
    monkeypatch.setattr(extraction, "_parse", {quote: doc}.get)
    fact = {"assertion_type": "fact", "predicate": "move", "source_quotes": {"turn": quote}}

    assert extraction.is_completed_event(fact, "move") is expected
