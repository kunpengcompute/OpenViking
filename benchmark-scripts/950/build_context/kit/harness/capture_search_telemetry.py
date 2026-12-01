# SPDX-License-Identifier: AGPL-3.0

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

from benchmark.locomo.openviking.run_eval import load_locomo_qa

ROOT = Path(os.environ["RUN_ROOT"])
URL = os.environ["OPENVIKING_URL"].rstrip("/") + "/api/v1/search/find"
OUTPUT = ROOT / "metrics" / "search_telemetry_raw.jsonl"
MAX_ATTEMPTS = int(os.environ.get("SEARCH_MAX_ATTEMPTS", "5"))


def capture(item):
    last_error = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            request_started = time.perf_counter()
            response = requests.post(
                URL,
                headers={"X-OpenViking-User": "sample_0"},
                json={
                    "query": item["question"],
                    "target_uri": "viking://user/sample_0/memories",
                    "limit": 50,
                    "telemetry": True,
                },
                timeout=600,
            )
            response.raise_for_status()
            response_received = time.perf_counter()
            payload = response.json()
            parsed_at = time.perf_counter()
            result = payload.get("result", {})
            return {
                "question_id": item["question_id"],
                "question_index": item["question_index"],
                "result_count": result.get("total", 0),
                "http_wall_ms": round((response_received - request_started) * 1000.0, 3),
                "response_parse_ms": round((parsed_at - response_received) * 1000.0, 3),
                "telemetry": payload.get("telemetry", {}),
                "attempts": attempt,
            }
        except requests.exceptions.RequestException as exc:
            last_error = exc
            if attempt < MAX_ATTEMPTS:
                backoff = min(2**attempt, 30)
                print(
                    f"retry {attempt}/{MAX_ATTEMPTS} {item['question_id']}: {exc}; sleep {backoff}s",
                    flush=True,
                )
                time.sleep(backoff)
    return {
        "question_id": item["question_id"],
        "question_index": item["question_index"],
        "result_count": 0,
        "http_wall_ms": None,
        "response_parse_ms": None,
        "telemetry": {},
        "error": str(last_error),
        "attempts": MAX_ATTEMPTS,
    }


def main():
    items = load_locomo_qa(str(ROOT / "raw" / "locomo10.json"), sample_index=0)
    records = []
    with ThreadPoolExecutor(max_workers=int(os.environ.get("SEARCH_CONCURRENCY", "4"))) as executor:
        futures = [executor.submit(capture, item) for item in items]
        for index, future in enumerate(as_completed(futures), 1):
            record = future.result()
            records.append(record)
            print(f"{index}/{len(items)} {record['question_id']}", flush=True)
    records.sort(key=lambda item: int(item["question_index"]))
    OUTPUT.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
