# SPDX-License-Identifier: AGPL-3.0

"""Opt-in small-run timing of the actual service; record no arguments or secrets."""

import asyncio
import contextvars
import functools
import json
import os
import struct
import time
from pathlib import Path

from openviking.pyagfs.async_client import AsyncAGFSClient
from openviking.server.bootstrap import main
from openviking.service.task_store import PersistentTaskStore
from openviking.service.task_tracker import TaskTracker
from openviking.session.session import Session

output = Path(os.environ["RUN_ROOT"]) / "metrics" / "diagnostic_spans.jsonl"
qos = None
latency = os.environ.get("OV_DIAG_CPU_LATENCY_US", "").strip()
if latency:
    qos = open("/dev/cpu_dma_latency", "wb", buffering=0)
    qos.write(struct.pack("i", int(latency)))
idle = []
for cpu in sorted(os.sched_getaffinity(0)):
    for state in sorted(Path(f"/sys/devices/system/cpu/cpu{cpu}/cpuidle").glob("state*")):
        idle.append(
            {
                "cpu": cpu,
                "state": state.name,
                **{
                    f: (state / f).read_text().strip()
                    for f in ["name", "latency", "disable", "usage", "time"]
                },
            }
        )
(output.parent / "idle_control.json").write_text(
    json.dumps(
        {
            "latency_qos_us": int(latency) if latency else None,
            "cpus": sorted(os.sched_getaffinity(0)),
            "idle_states": idle,
        }
    ),
    encoding="utf-8",
)
stream = output.open("a", encoding="utf-8", buffering=1)
worker_record = contextvars.ContextVar("worker_record", default=None)
overview_id = contextvars.ContextVar("overview_id", default=None)


class TimedClient:
    def __init__(self, client):
        self.client = client

    def __getattr__(self, name):
        original = getattr(self.client, name)
        if name != "stat":
            return original

        def timed(*args, **kwargs):
            record = worker_record.get()
            if record is None:
                return original(*args, **kwargs)
            item = {"enter_ns": time.perf_counter_ns()}
            cpu = time.thread_time_ns()
            try:
                return original(*args, **kwargs)
            finally:
                item["worker_cpu_ms"] = (time.thread_time_ns() - cpu) / 1e6
                item["leave_ns"] = time.perf_counter_ns()
                record.append(item)

        return timed


original_init = AsyncAGFSClient.__init__
original_run = AsyncAGFSClient.run


def timed_init(self, client):
    original_init(self, TimedClient(client))


async def timed_run(self, method_name, /, *args, **kwargs):
    if method_name != "stat":
        return await original_run(self, method_name, *args, **kwargs)
    calls = []
    token = worker_record.set(calls)
    start = time.perf_counter_ns()
    try:
        return await original_run(self, method_name, *args, **kwargs)
    finally:
        end = time.perf_counter_ns()
        worker_record.reset(token)
        stream.write(
            json.dumps(
                {
                    "method": "stat_worker",
                    "start_ns": start,
                    "end_ns": end,
                    "overview_id": overview_id.get(),
                    "task_id": id(asyncio.current_task()),
                    "calls": calls,
                }
            )
            + "\n"
        )


AsyncAGFSClient.__init__ = timed_init
AsyncAGFSClient.run = timed_run


def wrap(cls, name):
    original = getattr(cls, name)

    @functools.wraps(original)
    async def timed(*args, **kwargs):
        start = time.perf_counter_ns()
        cpu = time.process_time_ns()
        token = overview_id.set(start) if name == "_get_latest_completed_archive_overview" else None
        try:
            return await original(*args, **kwargs)
        finally:
            end = time.perf_counter_ns()
            stream.write(
                json.dumps(
                    {
                        "method": cls.__name__ + "." + name,
                        "overview_id": overview_id.get(),
                        "task_id": id(asyncio.current_task()),
                        "start_ns": start,
                        "end_ns": end,
                        "wall_ms": (end - start) / 1e6,
                        "process_cpu_ms": (time.process_time_ns() - cpu) / 1e6,
                    }
                )
                + "\n"
            )
            if token is not None:
                overview_id.reset(token)

    setattr(cls, name, timed)


for cls, names in [
    (
        Session,
        [
            "_prepare_phase2_archive_messages",
            "_collect_checkpoint_requests_for_phase2",
            "_get_latest_completed_archive_overview",
            "_hydrate_tool_outputs_for_extraction",
            "_run_usage_reporting",
            "_get_completed_archive_refs",
            "_scan_archive_states",
        ],
    ),
    (TaskTracker, ["start", "_load_for_update", "_persist_and_publish"]),
    (PersistentTaskStore, ["_write_task_payload"]),
    (AsyncAGFSClient, ["read", "write", "ls", "stat"]),
]:
    for name in names:
        wrap(cls, name)

if __name__ == "__main__":
    main()
