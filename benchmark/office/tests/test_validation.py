# Copyright (c) 2026 Huawei Technologies Co.,Ltd.
# SPDX-License-Identifier: AGPL-3.0

import json
from types import SimpleNamespace

import pytest

from benchmark.office.suites import benchmark
from benchmark.office.suites.common.execution import load_execution_profile
from benchmark.office.suites.common.validation import (
    MANIFEST,
    check_session,
    check_trace,
    configure,
    expected_snapshot,
    read_json,
    resolve,
)
from benchmark.paths import OFFICE_ROOT

CASES = {
    "schedule": (4000, 4000, 25, 0, True, 900, 450),
    "timesheet": (4000, 4000, 25, 0, True, 900, 300),
    "mail": (1600, 4000, 25, 0, True, 900, 550),
    "ppt_update": (4000, 16000, 25, 0, False, 1800, 120),
    "reqdoc_generation": (4000, 4000, 30, 2, True, 3600, 550),
}


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("mode", ["current", "baseline", "ordinary"])
def test_pinned_profiles(case, mode, tmp_path):
    tokens, chars, candidates, retries, todos, timeout, budget = CASES[case]
    execution = load_execution_profile(OFFICE_ROOT / "cases" / case / "execution.json")
    configure(execution, case, mode)
    assert execution["thinking"] is True
    assert execution["memory_extraction"] == (mode == "current")
    assert execution["memory_detail"] == "full"
    assert execution["memory_budget_tokens"] == tokens
    assert execution["memory_budget_chars"] == chars
    assert execution["enable_todos"] is todos
    assert execution["candidate_limit"] == candidates
    assert execution["memory_recall_retry_attempts"] == (retries if mode == "ordinary" else 0)
    assert execution["timeout_seconds"] == timeout
    assert execution["recall_timeout"] == 30
    assert execution["model_call_timeout_seconds"] == 180
    assert execution["context_window"] == 256000
    assert execution["max_tokens"] == 32768
    assert execution["recursion_limit"] == 1000
    snapshot = expected_snapshot(case, mode)
    assert snapshot["reader_config"]["enabled"] == (mode != "baseline")
    assert snapshot["reader_config"]["experience_enabled"] is False
    check_session({"config_snapshot": snapshot}, case, mode, tmp_path)
    record = read_json(tmp_path / "validation-config.json")
    assert record["budget_seconds"] == budget and record["repetitions"] == 3
    assert not record["differences"]
    assert f"tasks/{case}/Q.md" in record["sha256"]
    if case == "mail":
        assert {"datasets/mail/H.json", "datasets/mail/Q.json"} <= record["sha256"].keys()


@pytest.mark.parametrize(
    "path,value",
    [
        ("execution.model", "unexpected-model"),
        ("execution.profile.memory_extraction", True),
        ("execution.profile.thinking", False),
        ("execution.profile.native_tool_compression", False),
        ("execution.profile.memory_recall_retry_attempts", 1),
        ("context_config.tool_results", False),
        ("reader_config.experience_enabled", True),
        ("reader_config.recall_quotas", {"experiences": 1}),
        ("reader_config.recall_detail", "abstract"),
        ("reader_config.recall_max_tokens", 1600),
        ("reader_config.max_injected_chars", 1600),
        ("reader_config.candidate_limit", 30),
        ("reader_config.recall_limit", 2),
        ("reader_config.score_threshold", 0),
        ("reader_config.target_uris", []),
    ],
)
def test_resolved_drift_is_rejected(path, value, tmp_path):
    snapshot = expected_snapshot("schedule", "ordinary")
    node = snapshot
    *keys, field = path.split(".")
    for key in keys:
        node = node[key]
    node[field] = value
    with pytest.raises(ValueError, match=path):
        check_session({"config_snapshot": snapshot}, "schedule", "ordinary", tmp_path)
    assert read_json(tmp_path / "validation-config.json")["differences"] == [path]


def test_wrong_case_peer_and_spec(tmp_path):
    with pytest.raises(ValueError):
        resolve("unknown", "ordinary")
    with pytest.raises(ValueError):
        configure({}, "ppt_update", "current", peer="other")
    with pytest.raises(ValueError):
        configure({}, "reqdoc_generation", "current", spec=tmp_path / "other.json")
    for case in CASES:
        assert "--validate-config" in benchmark.command(case, [])


def test_preflight_secret_isolation_and_version_drift(tmp_path, monkeypatch):
    files = benchmark.deployment(read_json(MANIFEST))
    files["review_prompt"] = OFFICE_ROOT / "evaluation/AI_REVIEW_PROMPT.md"
    files["chat"]["api_key"] = "private-example"
    path = tmp_path / "receipt.json"
    benchmark.preflight(**files, receipt=path)
    assert "private-example" not in path.read_text()
    monkeypatch.setattr(benchmark.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="old"))
    with pytest.raises(ValueError, match="agent-browser"):
        benchmark.check_runtime(path, tmp_path)
    bad = tmp_path / "prompt.md"
    bad.write_text("outdated")
    with pytest.raises(ValueError, match="prompt_sha256"):
        benchmark.preflight(**{**files, "review_prompt": bad}, receipt=tmp_path / "wrong.json")
    files["ov"]["vlm"]["extra_request_body"]["thinking"]["type"] = "enabled"
    files["judge"]["chat_model"] = "other"
    with pytest.raises(ValueError, match="ov.vlm") as error:
        benchmark.preflight(**files, receipt=tmp_path / "bad.json")
    assert "judge.chat_model" in str(error.value)
    assert "private-example" not in str(error.value)
    assert not (tmp_path / "bad.json").exists()


def test_empty_pool_allows_system_guide_but_rejects_injected_human_text(tmp_path):
    human = {"type": "human", "content": "task"}
    guide = {"type": "system", "content": [{"text": "用户消息中的 [参考记忆] 是历史事实"}]}
    reply = {
        "type": "ai",
        "response_metadata": {"model_name": read_json(MANIFEST)["response_model"]},
    }
    trace = {
        "events": [
            {"event": "stage", "data": {"name": "memory_recall_result", "content": ""}},
            {"event": "model_input", "data": {"messages": [guide, human]}},
            {"event": "message", "data": {"message": reply}},
        ]
    }
    check_trace(trace, "current", tmp_path)
    human["content"] = "[参考记忆] prior [用户原文] task"
    with pytest.raises(ValueError):
        check_trace(trace, "current", tmp_path)
    human["content"] = "task"
    trace["events"][0]["data"]["content"] = "历史事实"
    with pytest.raises(ValueError):
        check_trace(trace, "ordinary", tmp_path)


def test_trace_requires_real_injection_and_checks_response_model(tmp_path):
    memory = {"event": "stage", "data": {"name": "memory_recall_result", "content": "memory"}}
    first = {
        "event": "model_input",
        "data": {"messages": [{"type": "human", "content": "memory + task"}]},
    }
    info = {"model_name": read_json(MANIFEST)["response_model"]}
    reply = {"event": "message", "data": {"message": {"type": "ai", "response_metadata": info}}}
    trace = {"events": [memory, first, reply]}
    check_trace(trace, "ordinary", tmp_path)
    with pytest.raises(ValueError):
        check_trace(trace, "baseline", tmp_path)
    first["data"]["messages"][0]["content"] = "task"
    with pytest.raises(ValueError):
        check_trace(trace, "ordinary", tmp_path)
    trace["events"] = [first, reply]
    check_trace(trace, "baseline", tmp_path)
    info["model_name"] = "other"
    with pytest.raises(ValueError):
        check_trace(trace, "baseline", tmp_path)


def test_scoring_receipt_matches_run_model_and_prompt(tmp_path):
    check_session(
        {"config_snapshot": expected_snapshot("timesheet", "ordinary")},
        "timesheet",
        "ordinary",
        tmp_path,
    )
    (tmp_path / "result.json").write_text(json.dumps({"run_id": "r1"}))
    (tmp_path / "validation-trace.json").write_text(json.dumps({"passed": True}))
    verdict = {
        "model": read_json(MANIFEST)["response_model"],
        "run_id": "r1",
        "prompt_sha256": benchmark.fingerprints("timesheet")["evaluation/AI_REVIEW_PROMPT.md"],
    }
    with pytest.raises(ValueError, match="review rows"):
        benchmark.check_review(tmp_path, verdict)
    verdict["tasks"] = [
        {
            "id": str(i),
            "content_status": "pass",
            "time_status": "in_budget",
            "completed_by_seconds": 300,
            "status": "pass",
        }
        for i in range(6)
    ]
    assert benchmark.check_review(tmp_path, verdict)["points"] == 6
    for field in ("model", "run_id", "prompt_sha256"):
        with pytest.raises(ValueError, match=field):
            benchmark.check_review(tmp_path, {**verdict, field: "other"})


def test_chat_session_resolution_for_all_modes(monkeypatch, tmp_path):
    from examples.deepagents_ov_context.chat import config, server

    manifest = read_json(MANIFEST)
    env = tmp_path / "benchmark.env"
    env.write_text(benchmark.chat_env(manifest))
    defaults = SimpleNamespace(
        context_config=config.load_context_config(env),
        reader_config=config.load_reader_config(env),
        commit_config=config.load_commit_defaults(env),
        ov_policy=config.load_ov_policy(env),
        agent_browser=True,
        office_skills=True,
        skill_sources=dict.fromkeys(manifest["chat"]["skills"]),
    )
    runtime = SimpleNamespace(
        environment=lambda key: SimpleNamespace(binding=lambda: None),
        environment_defaults=lambda env: defaults,
        model_config=SimpleNamespace(chat_model=manifest["model"]),
        model=None,
    )
    monkeypatch.setattr(server, "windowed_model", lambda *args: SimpleNamespace(profile={}))
    for case, settings in manifest["cases"].items():
        for mode in ("current", "ordinary", "baseline"):
            request = resolve(case, mode)
            if case == "ppt_update" and mode == "current":
                request["commit"] = {
                    **manifest["commit"],
                    **settings["h_commit"],
                    "commit_token_threshold_ratio": float(
                        manifest["commit"]["commit_token_threshold_ratio"]
                    ),
                }
            session = server.SessionInfo(
                session_id="s",
                user_id="u",
                account_id="a",
                created_at=0,
                agent_id=settings["peer"],
                execution=request,
            )
            snapshot = server.ChatRuntime.snapshot(runtime, session).model_dump(mode="json")
            check_session({"config_snapshot": snapshot}, case, mode)
