# Copyright (c) 2026 Huawei Technologies Co.,Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Resolve office benchmark settings, then compare them to the saved Chat session and trace."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from benchmark.office.suites.common.policy import acceptance_policy
from benchmark.paths import OFFICE_ROOT

MANIFEST = OFFICE_ROOT / "benchmark.json"


def read_json(path):
    return json.loads(path.read_bytes())


def sha256(path):
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def differences(actual, expected, prefix=""):
    """Report setting names only. Never dump a service config containing credentials."""
    errors = []
    for key, value in expected.items():
        name = f"{prefix}.{key}" if prefix else key
        if not isinstance(actual, dict) or key not in actual:
            errors.append(name)
        elif isinstance(value, dict):
            errors.extend(differences(actual[key], value, name))
        elif actual[key] != value or isinstance(actual[key], bool) != isinstance(value, bool):
            errors.append(name)
    return errors


def resolve(case, mode):
    config = read_json(MANIFEST)
    if case not in config["cases"] or mode not in ("current", "baseline", "ordinary"):
        raise ValueError(f"Unsupported case or mode: {case} {mode}")
    settings = config["cases"][case]
    local = read_json(OFFICE_ROOT / "cases" / case / "execution.json")
    shared = {
        **config["execution"],
        "enable_todos": settings["enable_todos"],
        "candidate_limit": settings["candidate_limit"],
        "mode": mode,
        "memory_extraction": mode == "current",
        "memory_recall_retry_attempts": settings["ordinary_retries"] if mode == "ordinary" else 0,
    }
    # Legacy standalone profiles retain their budgets. Shared values must agree.
    errors = differences(local, {k: v for k, v in shared.items() if k in local})
    if errors:
        raise ValueError(f"{case}: execution.json conflicts with benchmark.json: {errors}")
    return {**local, **shared}


def configure(execution, case, mode, *, spec=None, peer=None):
    config = read_json(MANIFEST)
    if (
        spec is not None
        and spec.resolve() != (OFFICE_ROOT / "cases" / case / "spec.json").resolve()
    ):
        raise ValueError(f"{case}: unexpected spec")
    if peer is not None and peer != config["cases"][case]["peer"]:
        raise ValueError(f"{case}: unexpected agent peer")
    if execution != read_json(OFFICE_ROOT / "cases" / case / "execution.json"):
        raise ValueError(f"{case}: unexpected execution profile")
    execution.update(resolve(case, mode))


def expected_snapshot(case, mode):
    config = read_json(MANIFEST)
    profile = resolve(case, mode)
    peer = config["cases"][case]["peer"]
    reader = {
        **config["reader"],
        "enabled": mode != "baseline",
        "candidate_limit": profile["candidate_limit"],
        "recall_timeout": profile["recall_timeout"],
        "recall_detail": profile["memory_detail"],
        "recall_max_tokens": profile["memory_budget_tokens"],
        "max_injected_chars": profile["memory_budget_chars"],
        "target_uris": ["viking://user/memories", f"viking://user/peers/{peer}/memories"],
    }
    # The snapshot can retain null for these two request overrides. Check the
    # resolved Reader above, including when replaying older sessions.
    profile.pop("recall_timeout")
    profile.pop("candidate_limit")
    return {
        "execution": {
            **config["chat"],
            "model": config["model"],
            "profile": profile,
            "ov_policy": config["ov_policy"],
        },
        "context_config": {
            **config["context"],
            "context_window": profile["context_window"],
            "output_reserve": profile["max_tokens"],
            "base_context_ratio": profile["base_context_ratio"],
            "capacity_ratio": profile["capacity_ratio"],
        },
        "commit_config": {
            **config["commit"],
            **(config["cases"][case].get("h_commit", {}) if mode == "current" else {}),
        },
        "reader_config": reader,
    }


def fingerprints(case):
    files = [
        MANIFEST,
        OFFICE_ROOT / "cases" / case / "execution.json",
        OFFICE_ROOT / "evaluation/policy.json",
        OFFICE_ROOT / "evaluation/scoring.py",
        OFFICE_ROOT / "evaluation/AI_REVIEW_PROMPT.md",
    ]
    files.extend(OFFICE_ROOT / "tasks" / case / f"{phase}.md" for phase in ("H", "Q"))
    if case == "mail":
        files.append(OFFICE_ROOT / "suites/mail/review.py")
        files.extend(OFFICE_ROOT / "datasets/mail" / f"{phase}.json" for phase in ("H", "Q"))
    spec = OFFICE_ROOT / "cases" / case / "spec.json"
    if spec.is_file():
        files.append(spec)
    return {f.relative_to(OFFICE_ROOT).as_posix(): sha256(f) for f in files}


def check_session(session, case, mode, output=None):
    expected = expected_snapshot(case, mode)
    errors = differences(session.get("config_snapshot"), expected)
    if output is not None:
        config = read_json(MANIFEST)
        policy = acceptance_policy(case)
        record = {
            "version": config["version"],
            "case": case,
            "mode": mode,
            "budget_seconds": policy["budget_seconds"],
            "repetitions": policy["repetitions"],
            "expected": expected,
            "differences": errors,
            "deployment_sha256": sha256(MANIFEST),
            "judge": {"model": config["model"], **config["judge"]},
            "sha256": fingerprints(case),
        }
        (output / "validation-config.json").write_text(
            json.dumps(record, indent=2), encoding="utf-8"
        )
    if errors:
        raise ValueError(f"{case}: session mismatch: {', '.join(errors)}")


def check_trace(trace, mode, output):
    config = read_json(MANIFEST)
    models = set()
    recalls = []
    first = None
    injected = False
    for event in trace["events"]:
        data = event["data"]
        message = data.get("message")
        if isinstance(message, dict) and message.get("type") == "ai":
            name = (message.get("response_metadata") or {}).get("model_name")
            if name:
                models.add(name)
        if data.get("name") == "memory_recall_result" and data.get("content"):
            recalls.append(data["content"])
        if first is None and event["event"] == "model_input":
            # The system guide explains the memory marker even for an empty pool.
            # The reader injects recalled text into the human message only.
            first = [
                str(m.get("content", ""))
                for m in data["messages"]
                if m.get("type") in ("human", "user") or m.get("role") == "user"
            ]
            injected = any(text in msg for text in recalls for msg in first)
    clean = not recalls and not any("[参考记忆]" in m for m in first or [])
    passed = bool(
        first
        and models == {config["response_model"]}
        and (injected if mode == "ordinary" else clean)
        and not any("/memories/experiences/" in text for text in recalls)
    )
    record = {"models": sorted(models), "injected": injected, "passed": passed}
    (output / "validation-trace.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    if not passed:
        raise ValueError(f"Benchmark model or memory injection mismatch: {record}")


async def prepare_ordinary_session(sdk, identity, sid):
    # Document generation uses its own four-type policy from the case specification.
    types = [
        "identity",
        "profile",
        "preferences",
        "entities",
        "events",
        "tools",
        "trajectories",
        "skills",
        "soul",
    ]
    policy = {"self": {"enabled": True}, "peer": {"enabled": True}, "memory_types": types}
    await sdk.create_session(session_id=sid, identity=identity, memory_policy=policy)
    saved = await sdk.get_session(sid, identity=identity)
    if set(saved["memory_policy"]["memory_types"]) != set(types):
        raise ValueError("H extraction policy differs from the ordinary memory whitelist")


async def prepare_browser_session(url: str, key: Path, account, user, peer, sid):
    from openviking_cli.client.http import AsyncHTTPClient
    from openviking_cli.client.identity import OVIdentity

    sdk = AsyncHTTPClient(
        url=url, auth_mode="trusted", api_key=key.read_text().strip(), profile_enabled=False
    )
    await sdk.initialize()
    try:
        from benchmark.office.suites.common.memory_inventory import memory_leaves

        identity = OVIdentity(account, user, peer)
        if await memory_leaves(sdk, identity):
            raise ValueError("Validation H requires an empty memory pool")
        await prepare_ordinary_session(sdk, identity, sid)
    finally:
        await sdk.close()
