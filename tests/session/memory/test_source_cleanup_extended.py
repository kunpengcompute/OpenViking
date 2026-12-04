"""Revoking one source must preserve independent support and durable cleanup work."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openviking.retrieve.evidence_retriever import EvidenceIndex
from openviking.session.memory import source_cleanup
from openviking_cli.exceptions import ConflictError

ROOT = "viking://user/alice/memories"
INDEX = "viking://user/alice/.index/evidence.json"


def test_partial_support_removal_rebuilds_only_surviving_quotes():
    original = {
        "memory_type": "entities",
        "name": "Alice",
        "aliases": ["Alice", "Old alias"],
        "content": "A merged claim that is no longer trustworthy.",
        "summary": "Stale summary.",
        "source_turn_ids": ["old", "live"],
        "fact_records": [
            {
                "source_turn_ids": ["old", "live"],
                "source_quotes": {"old": "Removed claim.", "live": "Surviving claim."},
            }
        ],
    }
    result = source_cleanup.prune_fields(original, lambda sid, fact: sid == "old")
    assert result["source_turn_ids"] == ["live"]
    assert result["fact_records"] == [
        {"source_turn_ids": ["live"], "source_quotes": {"live": "Surviving claim."}}
    ]
    assert result["content"] == result["summary"] == "Surviving claim."
    assert result["aliases"] == ["Alice"]
    assert original["fact_records"][0]["source_turn_ids"] == ["old", "live"]


def test_entity_without_quoted_facts_falls_back_to_name_after_revocation():
    original = {
        "memory_type": "entities",
        "name": "Alice",
        "aliases": ["Alice", "Revoked alias"],
        "source_turn_ids": ["old", "live"],
        "summary": "Unsupported merged content.",
    }
    result = source_cleanup.prune_fields(original, lambda sid, fact: sid == "old")
    assert result["content"] == result["summary"] == "Alice"
    assert result["aliases"] == ["Alice"]
    assert result["source_turn_ids"] == ["live"]


@pytest.mark.asyncio
async def test_cleanup_of_disappeared_root_revokes_vectors_and_persists_journal():
    uri = ROOT + "/facts/deleted.md"
    other = "viking://user/alice/peers/bob/memories/facts/live.md"
    index = EvidenceIndex()
    index.pending_memory_cleanup = [uri, other]
    fs = SimpleNamespace(
        exists=AsyncMock(return_value=False),
        write_file=AsyncMock(),
        _delete_from_vector_store=AsyncMock(),
        _uri_to_path=lambda uri, ctx=None: uri,
        _async_agfs=SimpleNamespace(
            pathlock_acquire_tree=AsyncMock(return_value="tree-lease"),
            pathlock_release=AsyncMock(),
        ),
    )
    result = await source_cleanup._cleanup_memory_root(
        fs, index, INDEX, "index-lease", [], "ctx", root=ROOT
    )
    assert result == {"updated": 0, "deleted": 0}
    assert index.pending_memory_cleanup == [other]
    saved = json.loads(fs.write_file.await_args.kwargs["content"])
    assert saved["pending_memory_cleanup"] == [other]
    fs._delete_from_vector_store.assert_awaited_once_with([ROOT + "/facts", uri], ctx="ctx")
    fs._async_agfs.pathlock_release.assert_awaited_once_with("tree-lease")


@pytest.mark.asyncio
async def test_truncated_listing_leaves_cleanup_journal_intact_and_releases_lease():
    index = EvidenceIndex()
    uri = ROOT + "/facts/card.md"
    index.pending_memory_cleanup = [uri]
    fs = SimpleNamespace(
        exists=AsyncMock(return_value=True),
        glob=AsyncMock(return_value={"matches": [uri], "truncated": True}),
        _uri_to_path=lambda uri, ctx=None: uri,
        _async_agfs=SimpleNamespace(
            pathlock_acquire_tree=AsyncMock(return_value="tree-lease"),
            pathlock_release=AsyncMock(),
        ),
    )
    with pytest.raises(ConflictError):
        await source_cleanup._cleanup_memory_root(
            fs, index, INDEX, "index-lease", ["old"], "ctx", root=ROOT
        )
    assert index.pending_memory_cleanup == [uri]
    fs._async_agfs.pathlock_release.assert_awaited_once_with("tree-lease")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "uri",
    [
        "viking://user/bob/memories/facts/private.md",
        "viking://user/alice/peers/../memories/facts/private.md",
        "viking://user/alice/peers/bob/extra/memories/facts/private.md",
    ],
)
async def test_foreign_cleanup_journal_is_rejected_before_any_memory_is_changed(uri):
    index = EvidenceIndex()
    index.pending_memory_cleanup = [uri]
    fs = SimpleNamespace(exists=AsyncMock(return_value=False))
    with pytest.raises(ValueError, match="out-of-scope"):
        await source_cleanup.cleanup_source_memories(fs, index, INDEX, "lease", [], "ctx")
    assert index.pending_memory_cleanup == [uri]
