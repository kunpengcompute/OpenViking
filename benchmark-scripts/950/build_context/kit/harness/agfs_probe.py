# SPDX-License-Identifier: AGPL-3.0

"""Read the same persisted memory files under default/QoS/default idle policy."""

import hashlib
import json
import os
import statistics
import struct
import time
from pathlib import Path

import requests


def union_ms(spans):
    intervals = sorted((s["start_ns"], s["end_ns"]) for s in spans)
    end = 0
    total = 0
    for start, stop in intervals:
        total += max(0, stop - max(start, end))
        end = max(end, stop)
    return total / 1e6


def main():
    root = Path(os.environ["RUN_ROOT"])
    smoke = json.loads((root / "metrics/smoke_validation.json").read_text())
    assert smoke["status"] == "passed"
    user = smoke["workload"]["user_id"]
    uris = sorted({uri for t in smoke["qa"]["traces"] for uri in t["retrieved_uris"]})
    assert uris
    session = requests.Session()
    session.trust_env = False
    session.headers["X-OpenViking-User"] = user
    url = os.environ["OPENVIKING_URL"] + "/api/v1/content/read"
    hashes = {}
    samples = []
    for label, latency in [("default_a", None), ("qos0_a", 0), ("qos0_b", 0), ("default_b", None)]:
        fd = None
        try:
            if latency is not None:
                fd = open("/dev/cpu_dma_latency", "wb", buffering=0)
                fd.write(struct.pack("i", latency))
            for iteration in range(12):
                for index, uri in enumerate(uris):
                    time.sleep(0.01)
                    start = time.perf_counter()
                    response = session.get(
                        url, params={"uri": uri, "offset": 0, "limit": -1}, timeout=60
                    )
                    response.raise_for_status()
                    payload = response.json()
                    assert payload["status"] == "ok"
                    content = payload["result"]
                    digest = hashlib.sha256(content.encode()).hexdigest()
                    assert hashes.setdefault(index, digest) == digest
                    samples.append(
                        {
                            "label": label,
                            "iteration": iteration,
                            "file_index": index,
                            "sha256": digest,
                            "bytes": len(content.encode()),
                            "request_id": response.headers["x-bench-request-id"],
                            "http_ms": (time.perf_counter() - start) * 1000,
                        }
                    )
        finally:
            if fd is not None:
                fd.close()
    time.sleep(0.1)
    assert not (root / "metrics/agfs_timing_error.txt").exists()
    records = [
        json.loads(line) for line in (root / "metrics/agfs_spans.jsonl").read_text().splitlines()
    ]
    requests_by_id = {r["request_id"]: r for r in records if r["kind"] == "http"}
    for sample in samples:
        rid = sample["request_id"]
        request = requests_by_id[rid]
        spans = [r for r in records if r["kind"] == "agfs" and r["request_id"] == rid]
        assert request["status"] == 200 and any(s["method"] == "read" and s["ok"] for s in spans)
        for span in spans:
            assert request["start_ns"] <= span["start_ns"] <= span["end_ns"] <= request["end_ns"]
        sample["service_ms"] = request["wall_ms"]
        sample["agfs_ms"] = union_ms(spans)
        sample["service_other_ms"] = request["wall_ms"] - sample["agfs_ms"]
        sample["agfs_calls"] = len(spans)
    summary = {}
    for label in ["default_a", "qos0_a", "qos0_b", "default_b"]:
        chosen = [r for r in samples if r["label"] == label and r["iteration"] >= 2]
        summary[label] = {
            "count": len(chosen),
            **{
                k: statistics.mean(r[k] for r in chosen)
                for k in ["http_ms", "service_ms", "agfs_ms", "service_other_ms", "agfs_calls"]
            },
        }
    write_spans = [r for r in records if r["kind"] == "agfs" and r["method"] == "write" and r["ok"]]
    assert write_spans and all(r["workers"] for r in write_spans)
    result = {
        "status": "passed",
        "formal_benchmark": False,
        "file_count": len(uris),
        "file_sha256": hashes,
        "gap_ms": 10,
        "warmup_iterations": 2,
        "measured_iterations": 10,
        "write_calls": len(write_spans),
        "summary": summary,
        "samples": samples,
    }
    (root / "metrics/agfs_probe.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(
        json.dumps({"status": "passed", "summary": summary, "write_calls": len(write_spans)}),
        flush=True,
    )


if __name__ == "__main__":
    main()
