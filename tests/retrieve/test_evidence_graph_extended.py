# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

import pytest

from openviking.retrieve import evidence_features
from openviking.retrieve.evidence_graph import build_edges, extract_graph_entity_signals, window_id
from openviking.retrieve.evidence_retriever import EvidenceIndex


def test_graph_keeps_independent_named_entity_and_title_signals(monkeypatch):
    spacy = pytest.importorskip("spacy")
    tokens = pytest.importorskip("spacy.tokens")
    doc = tokens.Doc(
        spacy.blank("en").vocab,
        words=["Dr.", "Ada", "edited", "src/Atlas.py", "in", "Paris", "on", "Tuesday", "."],
        spaces=[True, True, True, True, True, True, True, False, False],
    )
    doc.ents = [
        tokens.Span(doc, 0, 2, label="PERSON"),
        # Simulate an entity prediction inside a code reference.
        tokens.Span(doc, 3, 4, label="ORG"),
        tokens.Span(doc, 5, 6, label="GPE"),
        tokens.Span(doc, 7, 8, label="DATE"),
    ]
    monkeypatch.setattr(evidence_features, "_get_nlp", lambda text: lambda _: doc)

    signals = extract_graph_entity_signals(doc.text)

    assert [(signal.key, signal.family) for signal in signals] == [
        ("code:src/atlas.py", "regex"),
        ("person:dr. ada", "title"),
        ("person:dr. ada", "ner"),
        ("place:paris", "ner"),
    ]
    assert [signal.snippet for signal in signals] == [
        "Dr. Ada edited src/Atlas.py in Paris on Tuesday.",
        "Dr. Ada edited src/Atlas.py in Paris on Tuesday",
        "Dr. Ada edited src/Atlas.py in Paris on Tuesday",
        "Dr. Ada edited src/Atlas.py in Paris on Tuesday.",
    ]


def test_repeated_code_mentions_raise_confidence_across_windows(monkeypatch):
    monkeypatch.setattr(evidence_features, "_get_nlp", lambda text: None)
    index = EvidenceIndex()
    windows = []
    for archive, count in [(1, 2), (2, 1), (3, 1)]:
        uri = f"viking://user/alice/sessions/chat/history/archive_{archive:03d}"
        windows.append(window_id(uri))
        index.append_chunk(
            "chat",
            [{"id": f"source-{archive}-{i}", "text": "Reviewed parser.py."} for i in range(count)],
            user_space="viking://user/alice",
            archive_uri=uri,
            graph_enabled=True,
        )
        edge = index.graph["appears_in"][windows[0] + "|code:parser.py"]
        assert edge["weight"] == {1: 0.7, 2: 0.85, 3: 0.95}[archive]
        assert edge["support_window_ids"] == sorted(windows)

    assert edge["source_ids"] == ["source-1-0", "source-1-1"]
    assert edge["turn_ids"] == ["chat:0", "chat:1"]
    assert edge["signals"] == ["regex"]
    with pytest.raises(ValueError, match="confirmation threshold"):
        build_edges(index, windows, min_votes=0)
