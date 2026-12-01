# SPDX-License-Identifier: AGPL-3.0

import csv
import json
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from openai import OpenAI

from benchmark.locomo.openviking.locomo_prompts import get_answer_generation_prompt
from benchmark.locomo.openviking.run_eval import load_locomo_qa

ROOT = Path(os.environ["RUN_ROOT"])
DATASET = ROOT / "raw" / "locomo10.json"
QA_CSV = ROOT / "metrics" / "qa_results.csv"
ROWS_PATH = ROOT / "metrics" / "token_savings_rows.jsonl"
SUMMARY_PATH = ROOT / "metrics" / "token_savings_summary.json"
CONFIG = json.loads((ROOT / "ov.conf").read_text(encoding="utf-8"))
MODEL = CONFIG["vlm"]["model"]
BASE_URL = CONFIG["vlm"]["api_base"]


def full_context(sample: dict) -> str:
    conv = sample["conversation"]
    keys = sorted(
        (key for key in conv if key.startswith("session_") and not key.endswith("_date_time")),
        key=lambda key: int(key.split("_")[1]),
    )
    lines = []
    for key in keys:
        date = conv.get(f"{key}_date_time", "")
        if date:
            lines.append(f"[{date}]")
        for message in conv[key]:
            lines.append(f"{message.get('speaker', '')}: {message.get('text', '')}")
    return "\n".join(lines)


def usage_from_row(row: dict) -> int:
    usage = json.loads(row.get("token_usage", "{}") or "{}")
    return int(usage.get("prompt_tokens", 0) or 0)


def count_provider_tokens(prompt: str) -> tuple[int, str, float]:
    api_key = CONFIG["vlm"]["api_key"]
    client = OpenAI(base_url=BASE_URL, api_key=api_key, timeout=180)
    last = None
    for attempt in range(5):
        started = time.perf_counter()
        try:
            response = client.chat.completions.create(
                model=MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=1,
                temperature=0,
            )
            return (
                int(response.usage.prompt_tokens or 0),
                str(response.model or MODEL),
                (time.perf_counter() - started) * 1000,
            )
        except Exception as exc:
            last = exc
            time.sleep(min(2**attempt, 10))
    raise RuntimeError(str(last))


def main() -> None:
    with DATASET.open(encoding="utf-8") as handle:
        samples = json.load(handle)
    full_text = full_context(samples[0])
    qa_items = {item["question_id"]: item for item in load_locomo_qa(str(DATASET), sample_index=0)}
    with QA_CSV.open(encoding="utf-8", newline="") as handle:
        qa_rows = {row["question_id"]: row for row in csv.DictReader(handle)}

    def one(question_id: str) -> dict:
        item = qa_items[question_id]
        prompt = get_answer_generation_prompt(
            question=item["question"],
            search_results=[{"memory": full_text, "created_at": ""}],
            reference_date=item.get("question_time") or "2023",
        )
        full_tokens, resolved_model, elapsed_ms = count_provider_tokens(prompt)
        memory_tokens = usage_from_row(qa_rows[question_id])
        return {
            "question_id": question_id,
            "memory_prompt_tokens": memory_tokens,
            "full_context_prompt_tokens": full_tokens,
            "saved_prompt_tokens": full_tokens - memory_tokens,
            "saving_rate": (full_tokens - memory_tokens) / full_tokens if full_tokens else 0,
            "resolved_model": resolved_model,
            "full_context_count_elapsed_ms": round(elapsed_ms, 3),
        }

    rows = []
    with ThreadPoolExecutor(max_workers=int(os.environ.get("TOKEN_CONCURRENCY", "4"))) as pool:
        futures = {pool.submit(one, question_id): question_id for question_id in qa_items}
        for future in as_completed(futures):
            row = future.result()
            rows.append(row)
            print(row["question_id"], flush=True)
    rows.sort(key=lambda row: int(row["question_id"].split("qa")[-1]))
    ROWS_PATH.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    memory = [row["memory_prompt_tokens"] for row in rows]
    full = [row["full_context_prompt_tokens"] for row in rows]
    saved = [row["saved_prompt_tokens"] for row in rows]
    summary = {
        "count": len(rows),
        "memory_prompt_tokens": {"total": sum(memory), "mean": statistics.mean(memory)},
        "full_context_prompt_tokens": {"total": sum(full), "mean": statistics.mean(full)},
        "saved_prompt_tokens": {"total": sum(saved), "mean": statistics.mean(saved)},
        "saving_rate": sum(saved) / sum(full) if sum(full) else 0,
    }
    SUMMARY_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
