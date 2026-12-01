# SPDX-License-Identifier: AGPL-3.0

"""Service-local AGFS spans, correlated across HTTP and background tasks."""

import asyncio
import contextvars
import functools
import json
import os
import time
import uuid
from pathlib import Path

request_id = contextvars.ContextVar("bench_request_id", default=None)
worker_calls = contextvars.ContextVar("bench_agfs_workers", default=None)
stream = None


def emit(record):
    try:
        stream.write(json.dumps(record, separators=(",", ":")) + "\n")
    except Exception:
        # Instrumentation failures must not change the application response.
        try:
            (Path(os.environ["RUN_ROOT"]) / "metrics/agfs_timing_error.txt").touch()
        except Exception:
            pass


def install():
    global stream
    from fastapi import FastAPI

    from openviking.pyagfs.async_client import AsyncAGFSClient
    from openviking.telemetry import get_current_telemetry, get_current_telemetry_stage

    if getattr(AsyncAGFSClient, "_bench_agfs_timing", False):
        return
    AsyncAGFSClient._bench_agfs_timing = True
    stream = (Path(os.environ["RUN_ROOT"]) / "metrics/agfs_spans.jsonl").open(
        "a", encoding="utf-8", buffering=1
    )
    original_http = FastAPI.__call__

    @functools.wraps(original_http)
    async def http(self, scope, receive, send):
        if scope["type"] != "http":
            return await original_http(self, scope, receive, send)
        rid = uuid.uuid4().hex
        token = request_id.set(rid)
        start = time.perf_counter_ns()
        status = 0

        async def sending(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", []).append((b"x-bench-request-id", rid.encode()))
            await send(message)

        try:
            return await original_http(self, scope, receive, sending)
        finally:
            end = time.perf_counter_ns()
            path = scope.get("path", "")
            route = (
                "content.read"
                if path.endswith("/content/read")
                else "find"
                if path.endswith("/search/find")
                else "session"
                if "/sessions" in path
                else "other"
            )
            emit(
                {
                    "kind": "http",
                    "request_id": rid,
                    "route": route,
                    "status": status,
                    "start_ns": start,
                    "end_ns": end,
                    "wall_ms": (end - start) / 1e6,
                }
            )
            request_id.reset(token)

    FastAPI.__call__ = http
    original_init, original_run = AsyncAGFSClient.__init__, AsyncAGFSClient.run

    class WorkerClient:
        def __init__(self, client):
            self.client = client

        def __getattr__(self, name):
            original = getattr(self.client, name)
            if not callable(original):
                return original

            def call(*args, **kwargs):
                calls = worker_calls.get()
                if calls is None:
                    return original(*args, **kwargs)
                start, cpu = time.perf_counter_ns(), time.thread_time_ns()
                try:
                    return original(*args, **kwargs)
                finally:
                    calls.append(
                        {
                            "start_ns": start,
                            "end_ns": time.perf_counter_ns(),
                            "thread_cpu_ms": (time.thread_time_ns() - cpu) / 1e6,
                        }
                    )

            return call

    def init(self, client):
        original_init(self, WorkerClient(client))

    async def run(self, method_name, /, *args, **kwargs):
        calls = []
        token = worker_calls.set(calls)
        telemetry = get_current_telemetry()
        tid = getattr(telemetry, "telemetry_id", None)
        stage = get_current_telemetry_stage()
        start = time.perf_counter_ns()
        ok = False
        size = None
        try:
            result = await original_run(self, method_name, *args, **kwargs)
            ok = True
            if method_name == "read" and isinstance(result, (bytes, str)):
                size = len(result if isinstance(result, bytes) else result.encode())
            return result
        finally:
            end = time.perf_counter_ns()
            worker_calls.reset(token)
            emit(
                {
                    "kind": "agfs",
                    "method": method_name,
                    "request_id": request_id.get(),
                    "telemetry_id": tid,
                    "operation": getattr(telemetry, "operation", None),
                    "stage": stage,
                    "task_id": id(asyncio.current_task()),
                    "start_ns": start,
                    "end_ns": end,
                    "wall_ms": (end - start) / 1e6,
                    "ok": ok,
                    "read_bytes": size,
                    "workers": calls,
                }
            )

    AsyncAGFSClient.__init__, AsyncAGFSClient.run = init, run


if __name__ == "__main__":
    install()
    from openviking.server.bootstrap import main

    main()
