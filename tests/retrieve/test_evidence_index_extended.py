import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openviking.retrieve.evidence_retriever import EvidenceIndex, rebuild_graph_from_archives

ROOT = "viking://user/alice"
SESSION = ROOT + "/sessions/chat"


def test_rebuild_graph_keeps_only_authorized_unique_archive_membership(monkeypatch):
    monkeypatch.setattr("openviking.retrieve.evidence_features._get_nlp", lambda _: None)
    index = EvidenceIndex()
    index.append_chunk(
        "chat",
        [
            {"id": "first", "text": "parser.py changed"},
            {"id": "second", "text": "worker.py changed"},
        ],
        user_space=ROOT,
    )

    def archive(number, source_ids, session=SESSION):
        return {
            "archive_uri": f"{session}/history/archive_{number:03}",
            "session_uri": session,
            "source_ids": source_ids,
        }

    revoked = archive(1, ["missing"])
    unrelated = archive(2, ["second"], ROOT + "/sessions/another")
    accepted = archive(3, ["first"])
    duplicate = archive(4, ["first"])
    report = index.rebuild_graph([revoked, unrelated, accepted, duplicate])

    assert report == {"built": 1, "skipped": 4}
    graph = index.to_dict()["graph"]
    assert {w["archive_uri"] for w in graph["windows"].values()} == {accepted["archive_uri"]}
    assert set(graph["pending_archive_uris"]) == {
        revoked["archive_uri"],
        unrelated["archive_uri"],
        duplicate["archive_uri"],
    }
    assert graph["needs_rebuild"]
    assert index.resolve_sources(["first", "second"]) == index.get_turns(["chat:0", "chat:1"])

    restored = EvidenceIndex.from_dict(json.loads(json.dumps(index.to_dict())))
    assert restored.graph_unavailable
    complete = archive(5, ["second"])
    assert restored.rebuild_graph([accepted, complete]) == {"built": 2, "skipped": 0}
    assert not restored.graph_unavailable
    assert restored.graph_diagnostics()["window_count"] == 2
    assert restored.to_dict()["graph"]["pending_archive_uris"] == []


@pytest.mark.parametrize(
    "field", ["source_invalidations", "pending_memory_cleanup", "pending_source_updates"]
)
def test_invalid_persisted_lifecycle_state_is_rejected(field):
    data = EvidenceIndex().to_dict()
    data[field] = "malformed"
    with pytest.raises(ValueError, match="Invalid source lifecycle state"):
        EvidenceIndex.from_dict(data)


@pytest.mark.asyncio
async def test_archive_replay_ignores_nontext_messages_and_persists_via_lease(monkeypatch):
    monkeypatch.setattr("openviking.retrieve.evidence_features._get_nlp", lambda _: None)
    request_ctx = object()
    archive = f"{SESSION}/history/archive_001"
    index_uri = f"{ROOT}/.index/evidence.json"
    messages_uri = f"{archive}/messages.jsonl"
    index = EvidenceIndex()
    index.append_chunk("chat", [{"id": "m1", "text": "parser.py changed"}], user_space=ROOT)
    previous = json.dumps({"version": 3, "episodes": index.to_dict()["episodes"]})
    files = {
        index_uri: previous,
        messages_uri: (
            b'{"id":"m1","parts":[{"type":"text","text":"parser.py changed"}]}\n'
            b'{"parts":[{"type":"image"}]}\n'
        ),
    }
    directories = {
        f"{ROOT}/sessions": [{"name": "chat"}, "..", "escape/path"],
        f"{SESSION}/history": ["archive_001", "unrelated", {"size": 0}],
    }

    async def list_directory(uri, *, ctx):
        assert ctx is request_ctx
        return directories[uri]

    async def read_file(uri, *, ctx):
        assert ctx is request_ctx
        return files[uri]

    async def write_file(*, uri, content, ctx, lease_ref):
        assert ctx is request_ctx and lease_ref == "index-lease"
        files[uri] = content

    def index_path(uri, *, ctx):
        assert ctx is request_ctx and uri == index_uri
        return "index-path"

    lock = SimpleNamespace(
        pathlock_acquire_exact=AsyncMock(return_value="index-lease"),
        pathlock_release=AsyncMock(),
    )
    fs = SimpleNamespace(
        ls=list_directory,
        read_file=read_file,
        write_file=write_file,
        _uri_to_path=index_path,
        _async_agfs=lock,
    )

    assert await rebuild_graph_from_archives(fs, ROOT + "/", request_ctx) == {
        "built": 1,
        "skipped": 0,
        "archive_count": 1,
        "dry_run": True,
    }
    assert files[index_uri] == previous
    lock.pathlock_acquire_exact.assert_awaited_once_with("index-path", timeout_secs=30)
    lock.pathlock_release.assert_awaited_once_with("index-lease")

    await rebuild_graph_from_archives(fs, ROOT, request_ctx, dry_run=False)
    restored = await EvidenceIndex.load(fs, index_uri, request_ctx)
    assert restored.graph_diagnostics()["window_count"] == 1
    assert not restored.graph_unavailable
    assert [
        (row["source_id"], row["text"]) for row in restored.get_turns(["chat:0", "chat:1"])
    ] == [("m1", "parser.py changed")]
    assert lock.pathlock_release.await_count == 2
