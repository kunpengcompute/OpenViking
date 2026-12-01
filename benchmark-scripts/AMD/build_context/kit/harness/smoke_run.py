# SPDX-License-Identifier: AGPL-3.0

"""One isolated write + search + QA through the packaged benchmark functions."""

import asyncio
import json
import os
import platform
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE_ROOT))

from import_to_ov import viking_ingest  # noqa: E402

from benchmark.locomo.openviking.run_eval import run_vikingbot_chat  # noqa: E402


def main():
    run = Path(os.environ["RUN_ROOT"])
    user = f"smoke_{uuid.uuid4().hex[:12]}"
    question = "What is my favorite musical instrument? Answer in English."
    fact = "My favorite musical instrument is the marimba. I have played the marimba for ten years and practice it every evening. Please remember that the marimba is my favorite instrument."
    record = {
        "run_kind": "smoke",
        "formal_benchmark": False,
        "status": "running",
        "workload": {
            "user_id": user,
            "sessions": 1,
            "messages": 1,
            "questions": 1,
            "fact": fact,
            "question": question,
        },
        "started_at": datetime.now().astimezone().isoformat(),
        "environment": {
            "hostname": platform.node(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "source_commit": os.environ.get("OPENVIKING_SOURCE_COMMIT"),
            "runtime_version": os.environ.get("OPENVIKING_VERSION_LABEL"),
            "numa_node": os.environ.get("OV_NUMA_NODE"),
            "llm_model": os.environ.get("LLM_MODEL"),
            "embedding_model": os.environ.get("EMBEDDING_MODEL"),
            "cpu_affinity": sorted(os.sched_getaffinity(0)),
            "env_info": "env_info.json",
            "affinity": "affinity.json",
        },
    }
    started = time.perf_counter()
    try:
        write_started = time.perf_counter()
        write = asyncio.run(
            viking_ingest(
                [{"role": "user", "text": fact}],
                os.environ["OPENVIKING_URL"],
                user_id=user,
            )
        )
        write["wrapper_wall_ms"] = (time.perf_counter() - write_started) * 1000
        write["request_id"] = write.get("trace_id") or write.get("telemetry", {}).get("id")
        record["write"] = write
        if not write["request_id"]:
            raise RuntimeError("Write completed without a trace/telemetry request ID")
        write_stages = (
            write.get("telemetry", {}).get("summary", {}).get("write", {}).get("stages", {})
        )
        if not {"context_prepare", "parallel_extraction", "queue_drain"} <= write_stages.keys():
            raise RuntimeError("Write telemetry is missing required stage instrumentation")

        qa_started = time.perf_counter()
        answer, usage, _, iterations, tools, traces, prompt = run_vikingbot_chat(
            question,
            sample_id=user,
            question_id="smoke_0",
            openviking_url=os.environ["OPENVIKING_URL"],
            single_search_context_limit=50,
            single_search_rerank_limit=0,
            single_search_max_context_chars=30000,
            timeout=int(os.environ.get("REQUEST_TIMEOUT", "600")),
        )
        telemetry = traces[0].get("openviking_telemetry", {}) if traces else {}
        record["qa"] = {
            "answer": answer,
            "token_usage": usage,
            "iterations": iterations,
            "tools": tools,
            "traces": traces,
            "prompt": prompt,
            "request_id": telemetry.get("id"),
            "wrapper_wall_ms": (time.perf_counter() - qa_started) * 1000,
        }
        if answer.startswith("[SINGLE SEARCH ERROR]"):
            raise RuntimeError(answer)
        if not traces or not traces[0].get("context_uris") or "[READ ERROR]" in prompt:
            raise RuntimeError("QA did not read a valid stored memory")
        if traces[0].get("rerank_error"):
            raise RuntimeError(traces[0]["rerank_error"])
        if "marimba" not in prompt.lower() or "marimba" not in answer.lower():
            raise RuntimeError("Stored fact was not recovered correctly in QA")
        required_qa = {
            "client_initialize",
            "search_http",
            "context_select",
            "context_read",
            "rerank",
            "prompt_prepare",
            "answer_llm",
            "response_parse",
        }
        stages = usage.get("qa_stages_ms", {})
        if not required_qa <= stages.keys() or any(stages[key] < 0 for key in required_qa):
            raise RuntimeError("QA stage timing is incomplete or invalid")
        required_search = {
            "request_prepare",
            "collection_check",
            "embed_query",
            "vector_retrieval",
            "candidate_postprocess",
            "context_convert",
            "result_processing",
        }
        if (
            not telemetry.get("id")
            or not required_search <= telemetry.get("summary", {}).get("search", {}).keys()
        ):
            raise RuntimeError("HTTP search telemetry ID/stages are incomplete")
        record["status"] = "passed"
    except Exception as exc:
        record["status"] = "failed"
        record["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        record["finished_at"] = datetime.now().astimezone().isoformat()
        record["total_wall_ms"] = (time.perf_counter() - started) * 1000
        output = run / "metrics" / "smoke_validation.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Smoke passed: write + HTTP search telemetry + QA; {output}")


if __name__ == "__main__":
    main()
