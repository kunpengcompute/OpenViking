import json
import re
from datetime import datetime

import pytest

from openviking.retrieve import memory_sources
from openviking.retrieve.evidence_retriever import EvidenceIndex
from openviking.retrieve.memory_sources import load_memory_sources, verify_fact
from openviking.session.memory.deterministic_rules import _resolve_dates_in_text
from openviking.session.memory.fact_records import make_fact_records

USER = "viking://user/alice"
DATE = "2026-04-08T10:00:00+00:00"
TRIP = "我昨天去了上海旅游。"


@pytest.fixture(autouse=True)
def model_free_features(monkeypatch):
    def features(text):
        return [], set(re.findall(r"\w+", text.lower()))

    for module in ("evidence_retriever", "memory_sources"):
        monkeypatch.setattr(f"openviking.retrieve.{module}.extract_keys", features)
    # Chinese travel and kinship extraction have deterministic rule paths.
    monkeypatch.setattr("openviking.session.memory.fact_records._parse", lambda _: None)
    # Do not read or populate the process-wide cache with model-free extraction.
    monkeypatch.setattr(
        memory_sources, "_regenerated_facts", memory_sources._regenerated_facts.__wrapped__
    )


def record(text, source_id):
    facts = make_fact_records(
        text, "Alice", source_id, datetime.fromisoformat(DATE), _resolve_dates_in_text, role="user"
    )
    assert len(facts) == 1
    return facts[0]


def source_index():
    index = EvidenceIndex()
    index.append_chunk(
        "chat",
        [
            {"id": "trip", "text": TRIP, "speaker": "Alice", "role": "user", "date": DATE},
            {
                "id": "family",
                "text": "我儿子叫小明。",
                "speaker": "Alice",
                "role": "user",
                "date": DATE,
            },
        ],
        user_space=USER,
    )
    return index


@pytest.mark.parametrize(
    "invalid",
    [None, [], ["trip", "family"], [42], ["missing"]],
)
def test_fact_verification_requires_one_exact_indexed_source(invalid):
    fact = record(TRIP, "trip")
    index = source_index()
    assert verify_fact(fact, index)
    assert not verify_fact(dict(fact, source_turn_ids=invalid), index)
    assert not verify_fact(dict(fact, object="北京旅游"), index)
    assert not verify_fact("text without a structured record", index)


def test_fact_verification_reextracts_after_authorized_source_changes():
    index = source_index()
    fact = record(TRIP, "trip")
    assert verify_fact(fact, index)
    corrected = "我昨天去了北京旅游。"
    index.replace_source("trip", corrected, "Alice", DATE)
    assert not verify_fact(fact, index)
    assert verify_fact(record(corrected, "trip"), index)
    index.replace_source("trip", corrected, "Alice", "malformed date")
    assert not verify_fact(record(corrected, "trip"), index)


def card(**fields):
    return f"A summary is not evidence.\n\n<!-- MEMORY_FIELDS\n{json.dumps(fields)}\n-->"


class MemoryCardReader:
    def __init__(self, ctx, listings, cards):
        self.ctx = ctx
        self.listings = listings
        self.cards = cards
        self.reads = []
        self.roots = []

    async def glob(self, *, pattern, uri, ctx, force_fs, node_limit):
        assert ctx is self.ctx
        assert (pattern, force_fs, node_limit) == ("**/*.md", True, 2001)
        self.roots.append(uri)
        return self.listings[uri]

    async def read_file(self, path, *, ctx):
        assert ctx is self.ctx
        self.reads.append(path)
        value = self.cards[path]
        if isinstance(value, OSError):
            raise value
        return value


@pytest.mark.asyncio
async def test_memory_cards_deduplicate_and_only_return_verified_original_turns():
    ctx = object()
    entities, facts, events = (
        f"{USER}/memories/{name}" for name in ("entities", "facts", "events")
    )
    trip = record(TRIP, "trip")
    kin = record("我儿子叫小明。", "family")
    forged = dict(trip, id="forged", object="北京旅游")
    entity = f"{entities}/alice.md"
    fact = f"{facts}/travel.md"
    event = f"{events}/travel.md"
    bogus_event = f"{events}/same-day-unrelated.md"
    fs = MemoryCardReader(
        ctx,
        {
            entities: {
                "matches": [
                    entity,
                    f"{entities}/.hidden.md",
                    "viking://user/bob/memories/entities/private.md",
                ]
            },
            facts: {"matches": [fact, fact]},
            events: {"matches": [event, bogus_event]},
        },
        {
            entity: card(fact_records=[trip, {"subject": "invalid"}]),
            fact: card(
                fact_records=[trip, forged], scope="travel", quantity=1, time_expression="昨天"
            ),
            event: card(event_type="travel", fact_records=[trip, forged]),
            bogus_event: card(event_type="travel", fact_records=[kin]),
        },
    )

    index = source_index()
    hints = await load_memory_sources(
        fs, index, USER + "/", ctx, use_memories=True, use_events=True
    )

    assert fs.roots == [entities, facts, events]
    assert sorted(fs.reads) == sorted([entity, fact, event, bogus_event])
    assert hints.diagnostics == {
        "cards": 4,
        "rejected_facts": 2,
        "errors": [],
        "truncated": False,
        "records_checked": 7,
        "facts": 2,
        "events": 1,
    }
    assert [f["id"] for f in hints.facts] == [trip["id"], "forged"]
    (travel,) = hints.events
    assert (travel.date, travel.name, travel.ents, travel.member_turns) == (
        "2026-04-07",
        TRIP,
        {"alice"},
        ["chat:0"],
    )

    (hit,) = hints.candidates("去", index, limit=5)
    assert (hit["source_id"], hit["turn_id"], hit["text"]) == ("trip", "chat:0", TRIP)
    (selected,) = hints.selected_facts
    assert (selected["source_turn_ids"], selected["event_time"], selected["scope"]) == (
        ["trip"],
        "2026-04-07",
        "travel",
    )
    assert (selected["quantity"], selected["time_expression"], selected["source_role"]) == (
        1,
        "昨天",
        "user",
    )
    assert hints.diagnostics["verified_facts"] == 1
    assert hints.diagnostics["rejected_facts"] == 3
    assert hints.candidates("Alice", index, limit=5) == []
    assert hints.selected_facts == []


@pytest.mark.asyncio
async def test_card_read_failure_and_size_bounds_keep_legacy_summaries_out():
    ctx = object()
    facts = f"{USER}/memories/facts"
    denied, oversized, malformed, summary = (
        f"{facts}/{name}.md" for name in ("a-denied", "b-large", "c-malformed", "d-summary")
    )

    class PartialCardReader(MemoryCardReader):
        async def glob(self, *, uri, **kwargs):
            if uri.endswith("/entities"):
                raise PermissionError("forbidden")
            return await super().glob(uri=uri, **kwargs)

    fs = PartialCardReader(
        ctx,
        {facts: {"matches": [denied, oversized, malformed, summary]}},
        {
            denied: PermissionError("forbidden"),
            oversized: "x" * 2_000_001,
            malformed: card(fact_records="invalid"),
            summary: TRIP,
        },
    )
    hints = await load_memory_sources(fs, source_index(), USER, ctx, use_memories=True)

    assert set(fs.reads) == {denied, oversized, malformed, summary}
    assert hints.diagnostics == {
        "cards": 4,
        "rejected_facts": 1,
        "errors": [
            {"stage": "glob", "error_type": "PermissionError"},
            {"stage": "read", "error_type": "PermissionError"},
        ],
        "truncated": True,
        "records_checked": 0,
        "facts": 0,
        "events": 0,
    }
    assert hints.facts == []
    assert hints.events == []
