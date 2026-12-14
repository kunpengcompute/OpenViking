"""Embedding recovery keeps retry state sanitized and scanner failures isolated."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import openai
import pytest

from openviking.models.embedder import base
from openviking.retrieve import evidence_embedding as repair
from openviking.utils.circuit_breaker import CircuitBreakerOpen


@pytest.mark.asyncio
async def test_empty_embedding_is_terminal_and_does_not_persist_provider_text(monkeypatch):
    monkeypatch.setattr(
        base, "embed_compat", AsyncMock(return_value=SimpleNamespace(dense_vector=[]))
    )
    vector, state = await repair.embed_turn(object(), "private text", attempts=1)
    assert vector is None
    assert state == {
        "status": "failed",
        "attempts": 1,
        "error_class": "permanent",
        "error_type": "ValueError",
        "next_retry_at": None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "attempts,status,next_retry",
    [(1, "pending", 1030), (4, "pending", 1240), (5, "pending", 1300), (6, "failed", None)],
)
async def test_transient_embedding_retries_stop_at_attempt_limit(
    monkeypatch, attempts, status, next_retry
):
    monkeypatch.setattr(
        base, "embed_compat", AsyncMock(side_effect=ConnectionError("secret-token"))
    )
    monkeypatch.setattr(repair.time, "time", lambda: 1000)
    vector, state = await repair.embed_turn(object(), "message", attempts=attempts)
    assert vector is None
    assert state == {
        "status": status,
        "attempts": attempts,
        "error_class": "transient",
        "error_type": "ConnectionError",
        "next_retry_at": next_retry,
    }
    assert "secret-token" not in str(state)


@pytest.mark.asyncio
async def test_evidence_transport_errors_do_not_override_terminal_errors(monkeypatch):
    timeout = RuntimeError("OpenAI API error: Request timed out.")
    timeout.__cause__ = openai.APITimeoutError(
        request=httpx.Request("POST", "https://test.invalid")
    )
    connect = httpx.ConnectError("All connection attempts failed")
    invalid = RuntimeError("bad request")
    invalid.status_code = 400
    invalid.__cause__ = connect
    for exc, expected in [
        (timeout, "pending"),
        (connect, "pending"),
        (httpx.ReadTimeout(""), "pending"),
        (CircuitBreakerOpen("Circuit breaker is OPEN"), "pending"),
        (invalid, "failed"),
        (httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]"), "failed"),
        (RuntimeError("unexpected"), "failed"),
    ]:
        monkeypatch.setattr(base, "embed_compat", AsyncMock(side_effect=exc))
        _, state = await repair.embed_turn(object(), "message", attempts=1)
        assert state["status"] == expected, type(exc).__name__


@pytest.mark.asyncio
async def test_scan_continues_after_missing_account_and_failed_user(monkeypatch):
    repaired = []
    attempted_users = []
    directory_reads = []

    async def ls(path):
        return {
            "/local": [
                {"name": "_system", "isDir": True},
                {"name": "notes", "isDir": False},
                {"name": "gone", "isDir": True},
                {"name": "denied", "isDir": True},
                {"name": "tenant", "isDir": True},
            ],
            "/local/tenant/user": [
                {"name": "not-a-user", "isDir": False},
                {"name": "bad", "isDir": True},
                {"name": "alice", "isDir": True},
            ],
        }[path]

    async def list_accounts(path):
        directory_reads.append(path)
        if path == "/local/gone/user":
            raise FileNotFoundError(path)
        if path == "/local/denied/user":
            raise PermissionError(path)
        return await ls(path)

    fs = SimpleNamespace(_async_agfs=SimpleNamespace(ls=list_accounts))

    async def repair_user(actual_fs, uri, ctx):
        attempted_users.append(ctx.user.user_id)
        if ctx.user.user_id == "bad":
            raise PermissionError("unavailable index")
        repaired.append((actual_fs, uri, ctx.account_id, ctx.user.user_id, ctx.bypass_acl))

    monkeypatch.setattr(repair, "repair_embeddings", repair_user)
    await repair.EvidenceEmbeddingRepair(fs).scan_once()
    assert directory_reads == [
        "/local",
        "/local/gone/user",
        "/local/denied/user",
        "/local/tenant/user",
    ]
    assert attempted_users == ["bad", "alice"]
    assert repaired == [(fs, "viking://user/alice/.index/evidence.json", "tenant", "alice", True)]


@pytest.mark.asyncio
async def test_repair_scheduler_recovers_from_scan_error_and_stops_cleanly(monkeypatch):
    worker = repair.EvidenceEmbeddingRepair(object())
    recovered = asyncio.Event()
    calls = 0

    async def scan_once():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("temporary discovery failure")
        recovered.set()

    real_sleep = asyncio.sleep

    async def yield_control(_seconds):
        await real_sleep(0)

    monkeypatch.setattr(worker, "scan_once", scan_once)
    monkeypatch.setattr(repair.asyncio, "sleep", yield_control)
    worker.start()
    task = worker.task
    try:
        worker.start()
        assert worker.task is task
        await asyncio.wait_for(recovered.wait(), timeout=1)
    finally:
        await worker.stop()
    assert calls >= 2
    assert task.cancelled()
    assert worker.task is None
    await worker.stop()
