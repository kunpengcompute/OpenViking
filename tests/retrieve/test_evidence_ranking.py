import re

import pytest

from openviking.retrieve.evidence_retriever import EventNode, EvidenceIndex


@pytest.fixture(autouse=True)
def lexical_features(monkeypatch):
    def features(text):
        words = set(re.findall(r"\w+", text.lower()))
        return words & {"alice", "nora"}, words - {"alice", "nora"}

    for module in ("evidence_retriever", "evidence_ranking"):
        monkeypatch.setattr(f"openviking.retrieve.{module}.extract_keys", features)


def append(index, episode, *texts, embeddings=None):
    index.append_chunk(
        episode,
        [{"id": f"{episode}-{i}", "text": text} for i, text in enumerate(texts)],
        embeddings=embeddings,
    )


def ids(rows):
    return [row["source_id"] for row in rows]


@pytest.fixture
def transcript():
    index = EvidenceIndex()
    append(index, "a", "Alice launch_plan beacon", "Alice first reply", "Alice launch_plan")
    append(
        index,
        "b",
        "Alice unrelated",
        "Alice Nora launch_plan",
        "Alice another reply",
        embeddings=[None, [1, 0.1]],
    )
    append(index, "c", "Alice unrelated", "Alice launch_plan", "Alice last reply")
    append(index, "d", "Alice launch_plan", "Alice distant reply", "Alice beacon")
    return index


def test_legacy_uses_distinct_episodes_and_propagates_only_discriminative_keys(transcript):
    query = "Alice Nora launch_plan reply absent"
    # The frequent word "reply" and protagonist Alice are filtered out. Five
    # bigram hits remain eligible. The top three distinct anchors are b:1, a:0
    # and c:1. The second hit in a and the fourth episode do not open windows.
    expected = ["b-1", "a-0", "a-2", "c-1", "d-0", "a-1", "b-0", "b-2", "c-0", "c-2"]
    assert ids(transcript.retrieve(query, epi_window=1, propagate=False)) == expected
    assert ids(transcript.retrieve(query, epi_window=1)) == [*expected, "d-2"]
    assert ids(transcript.retrieve(query, top_k=2, epi_window=1)) == ["b-1", "a-0"]
    assert transcript.retrieve("Alice reply") == []
    assert transcript.retrieve("  ") == []
    assert EvidenceIndex().retrieve(query) == []


def test_semantic_anchor_uses_cosine_and_closure_can_extend_beyond_episode_window():
    index = EvidenceIndex()
    append(index, "a", "launch_plan", "launch_plan")
    append(
        index,
        "nearby",
        "lead-in",
        "actual launch details",
        "follow-up",
        embeddings=[None, [2, 0.5]],
    )
    append(index, "distractor", "large vector, weaker alignment", embeddings=[[4, 4]])

    search = {"top_k": 3, "epi_window": 0, "propagate": False}
    baseline = index.retrieve("launch_plan", **search)
    assert ids(baseline) == ["a-0", "a-1"]
    for query_vector in (None, [0, 0]):
        assert (
            index.retrieve("launch_plan", use_semantic=True, q_vec=query_vector, **search)
            == baseline
        )

    kwargs = dict(use_semantic=True, q_vec=[1, 0], sem_anchor_top=1, **search)
    assert ids(index.retrieve("launch_plan", closure_radius=-1, **kwargs)) == [
        "a-0",
        "a-1",
        "nearby-1",
    ]
    assert ids(index.retrieve("launch_plan", closure_radius=1, **kwargs)) == [
        "nearby-1",
        "nearby-0",
        "nearby-2",
    ]


def test_candidate_fusion_refines_lexical_matches_and_preserves_semantic_channel(transcript):
    transcript.append_chunk(
        "extra",
        [{"id": "extra-0", "text": "Nora unrelated"}, {"id": "extra-1", "text": "recording"}],
        embeddings=[None, [1, 0]],
        embedding_states=[{}, {"status": "embedded"}],
    )
    hits = transcript.retrieve_candidates("Nora launch_plan", limit=2, q_vec=[1, 0])
    assert ids(hits) == ["b-1", "extra-1"]
    assert (hits[0]["lexical_rank"], hits[0]["semantic_rank"]) == (1, 2)
    assert hits[1]["semantic_rank"] == 1
    assert hits[0]["score"] > hits[1]["score"]
    assert "lexical_rank" not in hits[1]
    assert {"emb", "embedding_state"}.isdisjoint(hits[1])
    assert "extra-0" not in ids(transcript.retrieve_candidates("Nora launch_plan", limit=50))
    assert "extra-0" in ids(transcript.retrieve_candidates("Nora", limit=50))


def test_only_date_matched_event_members_can_enter_without_prior_evidence(transcript, monkeypatch):
    events = [
        EventNode("dated", "2026-04-07", "date match", member_turns=["d:1", "missing:0"]),
        EventNode(
            "shared",
            "2026-04-08",
            "topic match",
            {"nora"},
            {"launch_plan", "unindexed"},
            ["a:2", "c:0"],
        ),
        EventNode("person", "2026-04-09", "participant only", {"nora"}, set(), ["a:1"]),
    ]
    transcript._events = events
    transcript._event_by_id = {event.id: event for event in events}
    monkeypatch.setenv("OV_EVENT_CAP", "0.1")
    monkeypatch.setattr(
        "openviking.retrieve.evidence_ranking.extract_labeled_ents",
        lambda _: {"DATE": {"April 7, 2026", "yesterday"}, "PERSON": {"nora"}},
    )
    search = {"top_k": 2, "epi_window": 0, "propagate": False}
    query = "Nora launch_plan unindexed"
    assert ids(transcript.retrieve(query, **search)) == ["b-1", "a-0"]
    assert ids(transcript.retrieve(query, use_events=True, **search)) == ["b-1", "d-1"]
    with_events = transcript.retrieve(
        query, use_events=True, top_k=15, epi_window=0, propagate=False
    )
    assert ids(with_events) == ["b-1", "a-0", "a-2", "c-1", "d-0", "d-1"]

    monkeypatch.delenv("OV_EVENT_CAP")
    assert ids(transcript.retrieve(query, use_events=True, event_top_k=1, **search)) == [
        "b-1",
        "a-2",
    ]
