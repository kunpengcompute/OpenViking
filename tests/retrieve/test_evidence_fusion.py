# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

from datetime import datetime

import pytest

from openviking.retrieve import evidence_features
from openviking.retrieve.evidence_fusion import (
    AuxHit,
    EvidenceIntent,
    classify_evidence_intent,
    fuse_auxiliary,
    graph_candidates,
    time_candidates,
)
from openviking.retrieve.evidence_graph import window_id
from openviking.retrieve.evidence_retriever import EvidenceIndex


@pytest.fixture
def index(monkeypatch):
    # Code entities and adjacent text still use the real regex extraction.
    monkeypatch.setattr(evidence_features, "_get_nlp", lambda text: None)
    return EvidenceIndex()


def append_window(index, session, archive, *messages):
    uri = f"viking://user/alice/sessions/{session}/history/archive_{archive:03d}"
    index.append_chunk(
        session,
        [
            {"id": f"{session}-{archive}-{i}", "text": text, "date": date}
            for i, (text, date) in enumerate(messages)
        ],
        user_space="viking://user/alice",
        archive_uri=uri,
        graph_enabled=True,
    )
    return window_id(uri)


def test_graph_expands_to_relevant_same_session_neighbors(index):
    before = append_window(
        index, "deploy", 1, ("Release notes require an approval.", "2026-06-01T09:00:00Z")
    )
    direct = append_window(
        index, "deploy", 2, ("The registry references parser.py.", "2026-06-01T10:00:00Z")
    )
    after = append_window(
        index,
        "deploy",
        3,
        ("The weather improved.", "2026-06-01T11:00:00Z"),
        ("The release checks passed.", "2026-06-01T12:00:00Z"),
    )
    append_window(index, "other", 1, ("A different release failed.", "2026-06-01T13:00:00Z"))

    question = "How is parser.py related to the release?"
    assert graph_candidates(index, question) == [
        AuxHit("deploy:1", "graph", 0.7, (direct,)),
        AuxHit("deploy:0", "graph", 0.35, (before,)),
        AuxHit("deploy:3", "graph", 0.35, (after,)),
    ]
    assert graph_candidates(index, question, per_seed=1) == [
        AuxHit("deploy:1", "graph", 0.7, (direct,))
    ]
    assert graph_candidates(index, "Is there a release?") == []
    index.graph_unavailable = True
    assert graph_candidates(index, question) == []


def test_graph_skips_common_seeds_but_keeps_rare_names(index):
    append_window(index, "chat", 1, *(("Read common.py.", "2026-06-01"),) * 5)
    rare = append_window(index, "deploy", 1, ("Inspect deploy.yaml.", "2026-07-01"))
    index.append_chunk(
        "background",
        [{"id": str(i), "text": "Unrelated conversation."} for i in range(4)],
    )

    assert graph_candidates(index, "Is common.py related to deploy.yaml?") == [
        AuxHit("deploy:0", "graph", 0.7, (rare,))
    ]


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("What was pending on 2026-12-31?", EvidenceIntent("HISTORICAL_DECISIONS", 0.7, "time")),
        ("2026年 12月有哪些决策？", EvidenceIntent("HISTORICAL_DECISIONS", 0.7, "time")),
        ("What is pending?", EvidenceIntent("OPEN_ITEMS", 0.7, "time")),
        ("Who is related to Ada?", EvidenceIntent("ENTITY_RELATIONS", 0.3, "graph")),
        ("Show 2026-02-30", EvidenceIntent("OTHER", 1.0, None)),
        ("Show 2026年13月", EvidenceIntent("OTHER", 1.0, None)),
    ],
)
def test_fusion_classifies_temporal_and_relational_queries(question, expected):
    assert classify_evidence_intent(question) == expected


def test_historical_query_uses_window_overlap_and_timezone_boundaries(index):
    boundary = append_window(
        index, "chat", 1, ("Decision before midnight.", "2027-01-01T00:59:59+01:00")
    )
    append_window(index, "chat", 2, ("Decision after midnight.", "2027-01-01T01:00:00+01:00"))
    append_window(index, "chat", 3, ("Unknown date.", "unrecorded"))
    overlapping = append_window(
        index,
        "chat",
        4,
        ("Discussion begins.", "2026-11-30T23:00:00Z"),
        ("Decision is recorded.", "2026-12-01T01:00:00Z"),
    )

    assert time_candidates(
        index,
        "Decisions in December 2026",
        now=datetime(2027, 1, 3),
        content_turn_ids=set(),
    ) == [
        AuxHit("chat:0", "time", 1.0, (boundary,)),
        AuxHit("chat:3", "time", 1.0, (overlapping,)),
        AuxHit("chat:4", "time", 1.0, (overlapping,)),
    ]


def test_pending_items_decay_and_require_content_support(index):
    old = append_window(index, "chat", 1, ("Review pending.", "2026-05-02"))
    latest = append_window(index, "chat", 2, ("Tests pending.", "2026-06-01T00:00:00Z"))
    append_window(index, "chat", 3, ("Completely unrelated.", "2026-06-02"))

    hits = time_candidates(
        index,
        "Which tasks are pending?",
        now=datetime(2026, 6, 1),
        content_turn_ids={"chat:0", "chat:1"},
    )

    assert [(hit.turn_id, hit.channel, hit.source_window_ids) for hit in hits] == [
        ("chat:1", "time", (latest,)),
        ("chat:0", "time", (old,)),
    ]
    assert [hit.raw_score for hit in hits] == pytest.approx([1.0, 0.3678794412])


def test_auxiliary_fusion_normalizes_scores_and_merges_shared_turn():
    original = [
        {"turn_id": "chat:0", "score": 10.0, "channels": ["content"]},
        {"turn_id": "chat:1", "score": 8.0, "channels": ["content"]},
    ]
    hits, diagnostics = fuse_auxiliary(
        original,
        [],
        [AuxHit("chat:1", "time", 0.5, ("a",)), AuxHit("chat:2", "time", 1.0, ("b",))],
        EvidenceIntent("OPEN_ITEMS", 0.7, "time"),
        candidate_limit=2,
    )

    assert [hit["turn_id"] for hit in hits] == ["chat:1", "chat:0"]
    assert [hit["score"] for hit in hits] == pytest.approx([0.71, 0.7])
    assert [hit["channels"] for hit in hits] == [["content", "time"], ["content"]]
    assert original[1] == {"turn_id": "chat:1", "score": 8.0, "channels": ["content"]}
    assert diagnostics == {
        "intent": "OPEN_ITEMS",
        "rho": 0.7,
        "selected_channels": ["content", "time"],
        "fallback_reason": None,
    }
