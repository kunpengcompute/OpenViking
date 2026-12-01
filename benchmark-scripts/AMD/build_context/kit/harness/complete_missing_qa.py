# SPDX-License-Identifier: AGPL-3.0

import csv
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from benchmark.locomo.openviking.run_eval import (
    load_locomo_qa,
    run_vikingbot_chat,
)

ROOT = Path(os.environ["RUN_ROOT"])
OPENVIKING_URL = os.environ["OPENVIKING_URL"]
CSV = ROOT / "metrics" / "qa_results.csv"


def one(item):
    response, usage, time_cost, iteration, tools, retrievals, prompt = run_vikingbot_chat(
        question=item["question"],
        question_time=item.get("question_time"),
        sample_id=item["sample_id"],
        question_id=item["question_id"],
        openviking_url=OPENVIKING_URL,
        single_search_context_limit=50,
        single_search_rerank_limit=0,
        timeout=int(os.environ.get("REQUEST_TIMEOUT", "600")),
        single_search_max_context_chars=30000,
    )
    return {
        "sample_id": item["sample_id"],
        "question_id": item["question_id"],
        "question_index": item["question_index"],
        "result": "",
        "question": item["question"],
        "answer": item["answer"],
        "category": item["category"],
        "question_time": item.get("question_time") or "",
        "evidence": json.dumps(item.get("evidence", [])),
        "evidence_text": json.dumps(item.get("evidence_text", [])),
        "response": response,
        "model_input_prompt": prompt,
        "token_usage": json.dumps(usage),
        "memory_prompt_tokens": usage["memory_prompt_tokens"],
        "memory_chars": usage.get("memory_chars", 0),
        "memory_tokenizer": usage.get("memory_tokenizer", ""),
        "time_cost": round(time_cost, 2),
        "iteration": iteration,
        "tools_used_names": json.dumps(tools),
        "retrieved_uris_by_iteration": json.dumps(retrievals),
        "is_invalid": item.get("is_invalid", False),
    }


def main():
    with CSV.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
        fieldnames = reader.fieldnames
    all_items = load_locomo_qa(str(ROOT / "raw" / "locomo10.json"), sample_index=0)
    all_ids = {item["question_id"] for item in all_items}
    valid_ids = {
        row["question_id"]
        for row in rows
        if not str(row.get("response", "")).startswith("[SINGLE SEARCH ERROR]")
        and int(float(row.get("memory_chars") or 0)) > 0
    }
    missing = all_ids - valid_ids
    rows = [row for row in rows if row["question_id"] not in missing]
    items = [item for item in all_items if item["question_id"] in missing]
    print(f"repair_count={len(items)}")
    repair_count = len(items)
    with ThreadPoolExecutor(max_workers=1) as executor:
        new_rows = list(executor.map(one, items))
    rows.extend(new_rows)
    rows.sort(key=lambda row: int(row["question_index"]))
    with CSV.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    remaining = sum(
        str(row.get("response", "")).startswith("[SINGLE SEARCH ERROR]")
        or int(float(row.get("memory_chars") or 0)) == 0
        for row in rows
    )
    (ROOT / "metrics" / "qa_repair_summary.json").write_text(
        json.dumps({"repair_count": repair_count, "remaining_failures": remaining}, indent=2),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
