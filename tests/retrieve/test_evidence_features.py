# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

import pytest

from openviking.retrieve import evidence_features as features


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (" 2026-08-09 ", "2026-08-09"),
        ("August 9, 2026", "2026-08-09"),
        ("9 Aug 2026", "2026-08-09"),
        ("9 Smarch 2026", None),
        ("next weekend", None),
    ],
)
def test_event_date_normalization(text, expected):
    assert features._normalize_date(text) == expected


def test_lexical_keys_use_lemmas_and_filter_entity_labels(monkeypatch):
    spacy = pytest.importorskip("spacy")
    tokens = pytest.importorskip("spacy.tokens")
    doc = tokens.Doc(
        spacy.blank("en").vocab,
        words=["Ada", "visited", "Paris", "on", "May", "8", "with", "two", "friends"],
        pos=["PROPN", "VERB", "PROPN", "ADP", "PROPN", "NUM", "ADP", "NUM", "NOUN"],
        lemmas=["Ada", "visit", "Paris", "on", "May", "8", "with", "two", "friend"],
    )
    doc.ents = [
        tokens.Span(doc, 0, 1, label="PERSON"),
        tokens.Span(doc, 2, 3, label="GPE"),
        tokens.Span(doc, 4, 6, label="DATE"),
        tokens.Span(doc, 7, 9, label="CARDINAL"),
    ]
    monkeypatch.setattr(features, "_get_nlp", lambda text: lambda _: doc)

    assert features.extract_keys(doc.text) == (
        ["ada", "paris", "may 8"],
        {
            "ada",
            "visit",
            "paris",
            "two",
            "friend",
            "ada_visit",
            "visit_paris",
            "paris_two",
            "two_friend",
        },
    )
    assert features.extract_labeled_ents(doc.text) == {
        "PERSON": {"ada"},
        "GPE": {"paris"},
        "DATE": {"may 8"},
    }


@pytest.mark.parametrize(
    ("session", "expected"),
    [
        ("sample11_3_s02_c017", ("sample11_3_s02", "s02", 17)),
        ("sample11_3_s02_c017_extra", None),
        ("project-chat", None),
    ],
)
def test_episode_identity_accepts_only_chunk_session_ids(session, expected):
    assert features.parse_episode_key(session) == expected
