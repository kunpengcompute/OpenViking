# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

from types import SimpleNamespace

import pytest

from openviking.retrieve import evidence_features
from openviking.retrieve.evidence_features import EventNode
from openviking.retrieve.evidence_retriever import EvidenceIndex
from openviking.retrieve.evidence_strategy import (
    apply_events,
    build_evidence_groups,
    retrieve_coverage,
    select_evidence_groups,
)


@pytest.fixture
def index(monkeypatch):
    spacy = pytest.importorskip("spacy")
    tokens = pytest.importorskip("spacy.tokens")
    vocab = spacy.blank("en").vocab

    def noun_tokens(text):
        words = text.split()
        return tokens.Doc(vocab, words=words, pos=["NOUN"] * len(words))

    monkeypatch.setattr(evidence_features, "_get_nlp", lambda text: noun_tokens)
    return EvidenceIndex()


def test_event_matches_boost_content_and_only_exact_date_can_add_sources(index):
    index.append_chunk(
        "chat",
        [
            {"id": "release", "text": "Ada worked on release notes."},
            {"id": "approval", "text": "Approval arrived from operations."},
            {"id": "unrelated", "text": "Ada wrote to the book club."},
            {"id": "followup", "text": "A review was scheduled."},
        ],
    )
    original = [{"turn_id": "chat:0", "score": 0.02}]
    events = [
        EventNode(
            "release", "2026-06-02", "Release", keys={"release"}, member_turns=["chat:0", "chat:3"]
        ),
        EventNode(
            "approval", "2026-06-01", "Approval", ents={"ada"}, member_turns=["chat:0", "chat:1"]
        ),
        EventNode("book", "2026-05-31", "Book club", ents={"ada"}, member_turns=["chat:2"]),
    ]

    hits, protected, diagnostics = apply_events(
        index, original, events, "Ada release 2026-06-01", top_k=3, cap=3.0
    )

    assert [hit["turn_id"] for hit in hits] == ["chat:0", "chat:1"]
    assert [hit["score"] for hit in hits] == pytest.approx([0.02 + 2.5 / 61, 2.0 / 61])
    assert hits[1]["source_id"] == "approval"
    assert protected == ["chat:0", "chat:1"]
    assert diagnostics["added_ids"] == ["chat:1"]
    assert [(event["id"], event["date_match"]) for event in diagnostics["matched"]] == [
        ("approval", True),
        ("release", False),
    ]
    assert original == [{"turn_id": "chat:0", "score": 0.02}]


async def no_vector(_query):
    return None


@pytest.mark.asyncio
async def test_exact_date_evidence_reserves_room_for_question_and_answer(index):
    index.append_chunk(
        "chat",
        [
            {"id": "distractor", "text": "Ada discussed a release", "speaker": "Ada"},
            {"id": "question", "text": "Was the registry ready?", "speaker": "Ada"},
            {"id": "answer", "text": "Operations approved it.", "speaker": "Lin"},
        ],
    )
    memories = SimpleNamespace(
        candidates=lambda *args: [],
        diagnostics={},
        events=[EventNode("approval", "2026-06-01", "Approval", member_turns=["chat:2"])],
        selected_facts=[{"source_turn_ids": ["question", "answer"]}],
    )

    evidence, diagnostics = await retrieve_coverage(
        index,
        "Ada release 2026-06-01",
        embed=no_vector,
        top_k=2,
        max_supplementary_queries=0,
        memory_sources=memories,
        event_cap=0.1,
    )

    assert diagnostics["queries"][0]["candidate_ids"] == ["chat:0"]
    assert diagnostics["events"]["added_ids"] == ["chat:2"]
    assert diagnostics["events"]["boosts"] == {"chat:2": pytest.approx(0.1 / 61)}
    assert [turn["source_id"] for turn in evidence] == ["question", "answer"]
    assert memories.selected_facts == [{"source_turn_ids": ["question", "answer"]}]


@pytest.mark.asyncio
async def test_historical_channel_hydrates_time_only_candidates(index):
    archive_uri = "viking://user/alice/sessions/chat/history/archive_001"
    index.append_chunk(
        "chat",
        [{"id": "approval", "text": "Operations approved deployment.", "date": "2026-06-01"}],
        user_space="viking://user/alice",
        archive_uri=archive_uri,
        graph_enabled=True,
    )

    evidence, diagnostics = await retrieve_coverage(
        index,
        "What happened on 2026-06-01?",
        embed=no_vector,
        top_k=1,
        max_supplementary_queries=0,
        use_time=True,
    )

    assert diagnostics["queries"][0]["candidate_ids"] == []
    assert diagnostics["fusion"]["selected_channels"] == ["content", "time"]
    assert diagnostics["fusion"]["candidate_ids"] == ["chat:0"]
    assert diagnostics["fusion"]["fallback_reason"] is None
    assert [(turn["source_id"], turn["text"]) for turn in evidence] == [
        ("approval", "Operations approved deployment.")
    ]


@pytest.mark.asyncio
async def test_missing_graph_preserves_content_and_reports_fallback(index):
    index.append_chunk("chat", [{"id": "release", "text": "release coordinated with operations"}])
    restored = EvidenceIndex.from_dict({"version": 3, "episodes": index.to_dict()["episodes"]})

    evidence, diagnostics = await retrieve_coverage(
        restored,
        "Who is related to the release",
        embed=no_vector,
        max_supplementary_queries=0,
        use_graph=True,
    )

    assert [turn["source_id"] for turn in evidence] == ["release"]
    assert diagnostics["fusion"]["fallback_reason"] == "graph_unavailable"
    assert diagnostics["fusion"]["selected_channels"] == ["content"]
    assert diagnostics["fusion"]["candidate_ids"] == []


def test_question_and_answer_remain_atomic_across_chunk_boundary(index):
    index.append_chunk(
        "sample3_s4_c1",
        [{"id": f"background-{i}", "text": "Background discussion."} for i in range(7)]
        + [{"id": "question", "text": "Who approved the release?", "speaker": "Ada"}],
    )
    index.append_chunk(
        "sample3_s4_c2",
        [{"id": "answer", "text": "Lin approved the release.", "speaker": "Miles"}],
    )
    hit = dict(index.get_turns(["sample3_s4:8"])[0], turn_id="sample3_s4:8", score=1.0)

    groups = build_evidence_groups(index, [hit])

    assert groups[0]["turn_ids"] == ["sample3_s4:7", "sample3_s4:8"]
    assert select_evidence_groups(groups, top_k=1) == []
    assert [turn["source_id"] for turn in select_evidence_groups(groups, top_k=2)] == [
        "question",
        "answer",
    ]
