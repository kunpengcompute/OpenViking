# Copyright (c) 2026 Huawei Technologies Co.,Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Deployment checks and fixed single-run entry point for the five office cases."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from benchmark.office.evaluation.scoring import score_review
from benchmark.office.suites.common.validation import (
    MANIFEST,
    differences,
    fingerprints,
    read_json,
    resolve,
    sha256,
)
from benchmark.paths import OFFICE_ROOT


def chat_env(config):
    """Render the non-secret Chat defaults used before per-session overrides."""
    profile = config["execution"]
    sections = {
        "OV_COMMIT": config["commit"],
        "OV_CONTEXT": {
            **config["context"],
            **{k: profile[k] for k in ("context_window", "base_context_ratio", "capacity_ratio")},
        },
        "OV_CHAT": config["ov_policy"],
        "OV_READER": {
            **config["reader_defaults"],
            **config["reader"],
            "recall_timeout": profile["recall_timeout"],
        },
        "CHAT_MODEL": {
            "thinking": profile["thinking"],
            "call_timeout_seconds": profile["model_call_timeout_seconds"],
        },
    }
    lines = []
    for prefix, settings in sections.items():
        for key, value in settings.items():
            raw = value if isinstance(value, str) else json.dumps(value)
            lines.append(f"{prefix}__{key.upper()}={raw}")
    return "\n".join(lines) + "\n"


def deployment(config):
    model = config["model"]
    return {
        "chat": {"chat_model": model},
        "judge": {"chat_model": model},
        "ov": {
            "vlm": {"model": model, **config["extraction"]},
            "embedding": {"dense": config["embedding"]},
        },
    }


def expected_receipt():
    config = read_json(MANIFEST)
    return {
        "sha256": {case: fingerprints(case) for case in config["cases"]},
        "checked": deployment(config),
    }


def preflight(chat, ov, judge, receipt, review_prompt):
    # Read service files on the deployment host. Never copy secrets into the Run.
    expected = deployment(read_json(MANIFEST))
    errors = differences({"chat": chat, "ov": ov, "judge": judge}, expected)
    if sha256(review_prompt) != sha256(OFFICE_ROOT / "evaluation/AI_REVIEW_PROMPT.md"):
        errors.append("judge.prompt_sha256")
    if errors:
        raise ValueError("Deployment mismatch: " + ", ".join(errors))
    with receipt.open("x", encoding="utf-8") as stream:
        json.dump(expected_receipt(), stream, indent=2)


def check_review(folder, review):
    record = read_json(folder / "validation-config.json")
    result = read_json(folder / "result.json")
    if record["differences"] or not read_json(folder / "validation-trace.json")["passed"]:
        raise ValueError("Invalid generation sample")
    if record["sha256"] != fingerprints(record["case"]):
        raise ValueError("Case files changed since generation")
    expected = {
        "run_id": result["run_id"],
        "model": read_json(MANIFEST)["response_model"],
        "prompt_sha256": record["sha256"]["evaluation/AI_REVIEW_PROMPT.md"],
    }
    errors = differences(review, expected)
    if errors:
        raise ValueError("Scoring receipt mismatch: " + ", ".join(errors))
    phase = "H" if record["mode"] == "current" else "Q"
    return score_review(record["case"], phase, review)


def check_runtime(receipt, tools):
    config = read_json(MANIFEST)
    if read_json(receipt) != expected_receipt():
        raise ValueError("Stale or incompatible deployment receipt")
    for binary, expected in (
        ("agent-browser", "agent-browser " + config["agent_browser"]),
        ("playwright", "Version " + config["playwright"]),
    ):
        result = subprocess.run(
            [str(tools / binary), "--version"],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if result.stdout.strip() != expected:
            raise ValueError(f"Unexpected {binary} version, expected {expected}")


def command(case, args):
    config = read_json(MANIFEST)
    settings = config["cases"][case]
    module = "benchmark.office.suites."
    if case in ("ppt_update", "reqdoc_generation"):
        module += case + ".run"
        fixed = ["--peer", settings["peer"]]
    else:
        module += "run"
        fixed = ["--case", case]
    # Append pinned arguments last so a forwarded option cannot override them.
    return [sys.executable, "-m", module, *args, *fixed, "--validate-config"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    check = sub.add_parser("preflight")
    for option in ("chat", "ov", "judge", "receipt", "review-prompt"):
        check.add_argument("--" + option, type=Path, required=True)
    audit = sub.add_parser("check-review")
    audit.add_argument("--run", required=True, type=Path)
    audit.add_argument("--review", required=True, type=Path)
    cases = list(read_json(MANIFEST)["cases"])
    run = sub.add_parser("run")
    run.add_argument("--receipt", type=Path, required=True)
    run.add_argument("--tools", type=Path, default=Path("/opt/ov-tools/node_modules/.bin"))
    run.add_argument("case", choices=cases)
    run.add_argument("runner_args", nargs=argparse.REMAINDER)
    sub.add_parser("show")
    sub.add_parser("chat-env")
    args = parser.parse_args()
    if args.action == "preflight":
        preflight(
            read_json(args.chat),
            read_json(args.ov),
            read_json(args.judge),
            args.receipt,
            args.review_prompt,
        )
    elif args.action == "check-review":
        print(json.dumps(check_review(args.run, read_json(args.review))))
    elif args.action == "chat-env":
        print(chat_env(read_json(MANIFEST)), end="")
    elif args.action == "show":
        print(json.dumps({case: resolve(case, "ordinary") for case in cases}, indent=2))
    else:
        check_runtime(args.receipt, args.tools)
        raise SystemExit(subprocess.call(command(args.case, args.runner_args)))


if __name__ == "__main__":
    main()
