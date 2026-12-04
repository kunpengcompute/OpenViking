# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

from datetime import datetime

import pytest

from openviking.session.memory import fact_records
from openviking.session.memory.deterministic_rules import _resolve_dates_in_text


@pytest.fixture
def parse_english(monkeypatch):
    # Supply dependency and NER annotations at the model boundary so the rules
    # are tested independently of the installed spaCy model and its predictions.
    English = pytest.importorskip("spacy.lang.en").English
    tokens_module = pytest.importorskip("spacy.tokens")
    tokenize = English().tokenizer
    docs = {}

    def add(text, heads, deps, pos, lemmas=None, entities=()):
        tokens = tokenize(text)
        doc = tokens_module.Doc(
            tokens.vocab,
            words=[token.text for token in tokens],
            spaces=[bool(token.whitespace_) for token in tokens],
            heads=heads,
            deps=deps.split(),
            pos=pos.split(),
            lemmas=lemmas.split() if lemmas else [token.lower_ for token in tokens],
        )
        doc.ents = [
            tokens_module.Span(doc, start, end, label=label) for start, end, label in entities
        ]
        docs[text] = doc

    monkeypatch.setattr(fact_records, "_parse", docs.get)
    return add


def add_moving_pronoun_parse(add):
    add(
        "He moved to Bern.",
        [1, 1, 1, 2, 1],
        "nsubj ROOT prep pobj punct",
        "PRON VERB ADP PROPN PUNCT",
        "he move to Bern .",
    )


def records(text):
    return fact_records.make_fact_records(
        text, "Maya", "turn-1", datetime(2024, 3, 6), _resolve_dates_in_text, role="user"
    )


def test_copular_kinship_preserves_multitoken_name(parse_english):
    text = "My mom is Ada Lovelace."
    parse_english(
        text,
        [1, 2, 2, 4, 2, 2],
        "poss nsubj ROOT compound attr punct",
        "PRON NOUN AUX PROPN PROPN PUNCT",
        "my mom be Ada Lovelace .",
    )
    relation = next(row for row in records(text) if row["predicate"] == "has_mother")

    assert (relation["subject"], relation["object"]) == ("Maya", "Ada Lovelace")
    assert relation["roles"]["patient"] == "Ada Lovelace"
    assert relation["source_quotes"] == {"turn-1": text}


def test_copular_relation_preserves_in_law_qualifier(parse_english):
    text = "Ada is my sister-in-law."
    parse_english(
        text,
        [1, 1, 3, 1, 3, 3, 5, 5, 1],
        "nsubj ROOT poss attr punct prep punct pobj punct",
        "PROPN AUX PRON NOUN PUNCT ADP PUNCT NOUN PUNCT",
        "Ada be my sister - in - law .",
    )

    relations = [row for row in records(text) if row["predicate"].startswith("has_")]

    assert [(row["subject"], row["predicate"], row["object"]) for row in relations] == [
        ("Maya", "has_sister_in_law", "Ada")
    ]


def test_unnamed_person_uses_possessive_kinship_label(parse_english):
    text = "My brother moved to Boston."
    parse_english(
        text,
        [1, 2, 2, 2, 3, 2],
        "poss nsubj ROOT prep pobj punct",
        "PRON NOUN VERB ADP PROPN PUNCT",
        "my brother move to Boston .",
    )
    parse_english("My brother", [1, 1], "poss ROOT", "PRON NOUN")

    assert [(row["subject"], row["predicate"], row["object"]) for row in records(text)] == [
        ("Maya", "has_brother", "Maya's brother"),
        ("Maya's brother", "move", "to Boston"),
    ]


def test_actor_is_distinct_from_addressee(parse_english):
    text = "Liam, my sister Ada moved to Boston."
    parse_english(
        "my sister Ada moved to Boston.",
        [1, 3, 1, 3, 3, 4, 3],
        "poss nsubj appos ROOT prep pobj punct",
        "PRON NOUN PROPN VERB ADP PROPN PUNCT",
        "my sister Ada move to Boston .",
    )
    parse_english("my sister Ada", [1, 1, 1], "poss ROOT appos", "PRON NOUN PROPN")

    relation, action = records(text)

    assert (relation["subject"], relation["predicate"], relation["object"]) == (
        "Maya",
        "has_sister",
        "Ada",
    )

    assert action["subject"] == "Ada"
    assert action["roles"]["actor"] == "Ada"
    assert action["roles"]["addressees"] == ["Liam"]
    assert action["source_quotes"] == {"turn-1": text}


def test_omitted_subject_in_coordinated_clause_inherits_first_actor(parse_english):
    parse_english(
        "I moved to Bern",
        [1, 1, 1, 2],
        "nsubj ROOT prep pobj",
        "PRON VERB ADP PROPN",
        "I move to Bern",
    )
    parse_english("went to Paris.", [0, 0, 1, 0], "ROOT prep pobj punct", "VERB ADP PROPN PUNCT")
    parse_english(
        "I went to Paris.",
        [1, 1, 1, 2, 1],
        "nsubj ROOT prep pobj punct",
        "PRON VERB ADP PROPN PUNCT",
        "I go to Paris .",
    )

    rows = records("I moved to Bern but went to Paris.")

    assert [(row["subject"], row["predicate"], row["object"]) for row in rows] == [
        ("Maya", "move", "to Bern"),
        ("Maya", "go", "to Paris"),
    ]
    assert [row["source_quotes"]["turn-1"] for row in rows] == [
        "I moved to Bern",
        "went to Paris.",
    ]


def test_pronouns_and_possessives_use_unique_local_subject(parse_english):
    first = "Oliver laughed."
    second = "He cleaned his blue car in his garage."
    parse_english(first, [1, 1, 1], "nsubj ROOT punct", "PROPN VERB PUNCT")
    parse_english(
        second,
        [1, 1, 4, 4, 1, 1, 7, 5, 1],
        "nsubj ROOT poss amod dobj prep poss pobj punct",
        "PRON VERB PRON ADJ NOUN ADP PRON NOUN PUNCT",
        "he clean his blue car in his garage .",
    )

    action = records(f"{first} {second}")[1]

    assert action["roles"] == {
        "actor": "Oliver",
        "patient": "blue car",
        "patient_owner": "Oliver",
        "location": "garage",
        "location_owner": "Oliver",
        "addressees": [],
    }
    assert action["resolution_evidence"] == [
        {"mention": mention, "resolved_to": "Oliver", "antecedent_quote": first}
        for mention in ["He", "his", "his"]
    ]
    assert action["source_quotes"] == {"turn-1": second}


def test_named_location_owner_keeps_competing_possessive_unresolved(parse_english):
    first = "Oliver laughed."
    second = "He cleaned his car in Ada's garage."
    parse_english(first, [1, 1, 1], "nsubj ROOT punct", "PROPN VERB PUNCT")
    parse_english(
        second,
        [1, 1, 3, 1, 1, 7, 5, 4, 1],
        "nsubj ROOT poss dobj prep poss case pobj punct",
        "PRON VERB PRON NOUN ADP PROPN PART NOUN PUNCT",
        "he clean his car in Ada 's garage .",
    )

    action = records(f"{first} {second}")[1]

    assert action["roles"]["actor"] == "Oliver"
    assert action["roles"]["patient_owner"] is None
    assert action["roles"]["location_owner"] == "Ada"
    assert [item["mention"] for item in action["resolution_evidence"]] == ["He"]


def test_pronoun_after_incidental_name_stays_attributed_to_speaker(parse_english):
    parse_english("I met Oliver.", [1, 1, 1, 1], "nsubj ROOT dobj punct", "PRON VERB PROPN PUNCT")
    add_moving_pronoun_parse(parse_english)

    row = records("I met Oliver. He moved to Bern.")[-1]

    assert (row["subject"], row["predicate"], row["object"]) == (
        "Maya",
        "states",
        "He moved to Bern.",
    )
    assert row["resolution_evidence"] == []


def test_contracted_description_can_supply_local_subject(parse_english):
    parse_english(
        "Oliver's hilarious.", [2, 0, 2, 2], "poss case ROOT punct", "PROPN PART ADJ PUNCT"
    )
    parse_english("hilarious", [0], "ROOT", "ADJ")
    add_moving_pronoun_parse(parse_english)

    row = records("Oliver's hilarious. He moved to Bern.")[-1]

    assert (row["subject"], row["predicate"]) == ("Oliver", "move")
    assert row["resolution_evidence"] == [
        {"mention": "He", "resolved_to": "Oliver", "antecedent_quote": "Oliver's hilarious."}
    ]


def test_reported_quote_stays_an_attributed_report(parse_english):
    text = 'Rowan said "I moved to Bern."'
    parse_english(
        "I moved to Bern.",
        [1, 1, 1, 2, 1],
        "nsubj ROOT prep pobj punct",
        "PRON VERB ADP PROPN PUNCT",
    )
    (row,) = records(text)

    assert (row["subject"], row["predicate"], row["assertion_type"]) == ("Maya", "states", "report")
    assert row["source_quotes"] == {"turn-1": text}


def test_relative_week_and_absolute_month_keep_distinct_precision(monkeypatch):
    monkeypatch.setattr(fact_records, "_parse", lambda _: None)
    month, week = records("I relocated in June 2023. I moved last week.")

    assert (month["time"], month["time_precision"]) == ("2023-06", "month")
    assert (week["time"], week["time_precision"]) == ("2024-02-28", "week")
    assert month["recorded_at"] == week["recorded_at"] == "2024-03-06T00:00:00"


def test_named_alias_respects_entity_boundaries_and_category(parse_english):
    text = "Ada Lovelace arrived."
    parse_english(
        text,
        [1, 2, 2, 2],
        "compound nsubj ROOT punct",
        "PROPN PROPN VERB PUNCT",
        entities=[(0, 2, "PERSON")],
    )
    date = "We arrived Monday."
    parse_english(
        date,
        [1, 1, 1, 1],
        "nsubj ROOT npadvmod punct",
        "PRON VERB PROPN PUNCT",
        entities=[(2, 3, "DATE")],
    )
    organization = "Microsoft hired me."
    parse_english(
        organization,
        [1, 1, 1, 1],
        "nsubj ROOT dobj punct",
        "PROPN VERB PRON PUNCT",
        entities=[(0, 1, "ORG")],
    )

    assert not fact_records.alias_in_text("Ada", text, "person")
    assert fact_records.alias_in_text("Ada_Lovelace", text, "person")
    assert not fact_records.alias_in_text("Monday", date)
    assert not fact_records.alias_in_text("Microsoft", organization, "person")
    assert fact_records.alias_in_text("Microsoft", organization, "organization")
