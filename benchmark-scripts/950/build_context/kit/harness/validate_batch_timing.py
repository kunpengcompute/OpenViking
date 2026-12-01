# SPDX-License-Identifier: AGPL-3.0

"""Validate per-commit critical batch timing against its parent interval."""

import csv
import json
import os
from pathlib import Path

run = Path(os.environ["RUN_ROOT"])
rows = []
keys = ("enqueue", "window_wait", "dispatch_wait", "batch_execute", "result_return")
with (run / "metrics/import_success.csv").open(encoding="utf-8-sig") as stream:
    for session in csv.DictReader(stream):
        for telemetry in json.loads(session["telemetry_json"]):
            write = telemetry["summary"]["write"]
            stages = write["stages"]
            batch = write.get("streaming_batch")
            if not batch:
                continue
            groups = batch["groups"]
            critical_index = batch.get("critical_group", 0)
            critical = groups[critical_index]
            assert critical["submit_end"] == max(g["submit_end"] for g in groups)
            for group in groups:
                assert all(group.get(k, 0) >= 0 for k in keys)
                assert (
                    abs(
                        sum(group.get(k, 0) for k in keys)
                        - (group["submit_end"] - group["submit_start"]) * 1000
                    )
                    < 0.001
                )
            prefix = "long_term.streaming.merge_detail."
            children = sum(v["duration_ms"] for k, v in stages.items() if k.startswith(prefix))
            parent = stages["long_term.streaming.merge_wait_apply"]["duration_ms"]
            assert -0.02 <= parent - children < 100, (telemetry["id"], parent, children)
            rows.append(
                {
                    "request_id": telemetry["id"],
                    "parent_ms": parent,
                    "children_ms": children,
                    "boundary_ms": parent - children,
                    "critical_group": critical_index,
                    "groups": groups,
                }
            )
assert rows, "No batch timing observations"
(run / "metrics/batch_timing_validation.json").write_text(
    json.dumps({"passed": True, "commits": rows}, indent=2)
)
print("Batch timing validated:", len(rows), "commits")
