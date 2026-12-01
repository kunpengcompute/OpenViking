# Copyright (c) 2026 Huawei Technologies Co.,Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Capture original revisions and export evidence without synthesizing grades."""

import asyncio
import hashlib
import io
import json
import sys

from benchmark.office.suites import run as office_runner
from benchmark.office.suites.common.audit import RunAudit
from benchmark.office.suites.common.evidence import export_evidence


async def test_mail_runner_shares_h_memory_and_audits_each_workspace(
    resilient_chat, tmp_path, monkeypatch
):
    client, runtime, ov = resilient_chat
    registry = tmp_path / "registry"
    registry.mkdir()
    monkeypatch.setenv("OV_BENCHMARK_REGISTRY", str(registry))
    for phase, workspace in (("H", "mail-history"), ("Q", "mail-query")):
        (registry / f"{workspace}.json").write_text(
            json.dumps(
                {
                    "namespace": workspace,
                    "case": "office",
                    "task_case": "mail",
                    "task_phase": phase,
                    "task_version": "fixture",
                    "mail_ready": True,
                    "anchor": "2026-11-01T09:00+08:00",
                    "employee": {"number": "100001", "name": "Test", "department": "Test"},
                }
            )
        )

    memory_text = "Read the message content separately from its subject."
    memory_pool = {}
    ov.recalled = []

    async def ov_response(request):
        identity = tuple(
            request.headers[name]
            for name in ("x-openviking-account", "x-openviking-user", "x-openviking-actor-peer")
        )
        path = request.url.path
        if path.endswith("/commit"):
            memory_pool[identity] = [
                {**ov.memory, "abstract": memory_text, "overview": memory_text}
            ]
        if path.startswith("/api/v1/search/"):
            ov.recalled = memory_pool.get(identity, [])

    ov.fault = ov_response
    loop = asyncio.get_running_loop()

    def urlopen(request, timeout):
        response = asyncio.run_coroutine_threadsafe(
            client.request(
                request.get_method(),
                request.full_url,
                headers=request.headers,
                content=request.data,
            ),
            loop,
        ).result(timeout=10)
        response.raise_for_status()
        return io.BytesIO(response.content)

    monkeypatch.setattr(office_runner.urllib.request, "urlopen", urlopen)

    async def run_case(phase, workspace, mode):
        output = tmp_path / phase
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "office-run",
                "--case",
                "mail",
                "--phase",
                phase,
                "--workspace",
                workspace,
                "--user",
                "mail-seed",
                "--mode",
                mode,
                "--registry",
                str(registry),
                "--output",
                str(output),
                "--chat-url",
                str(client.base_url),
            ],
        )
        await asyncio.to_thread(office_runner.main)
        (folder,) = output.iterdir()
        session = json.loads((folder / "session.json").read_text())
        evidence = json.loads((folder / "evidence.json").read_text())
        assert session["user_id"] == "mail-seed"
        assert session["workspace"] == workspace
        assert runtime.store.get(session["session_id"]).workspace == workspace
        assert evidence["phase"] == phase
        assert evidence["manifest"]["reference"]["workspace"] == workspace
        return session["session_id"], json.loads((folder / "trace.json").read_text())

    h_session, _ = await run_case("H", "mail-history", "current")
    receipt = await client.post(f"/api/sessions/{h_session}/memory")
    assert receipt.status_code == 200 and receipt.json()["task_id"] is not None
    status = await client.get(f"/api/sessions/{h_session}/memory")
    assert status.json()["status"] == "completed"

    q_session, trace = await run_case("Q", "mail-query", "ordinary")
    assert h_session != q_session
    first_input = next(
        event["data"] for event in trace["events"] if event["event"] == "model_input"
    )
    user_message = next(
        message for message in first_input["messages"] if message["type"] == "human"
    )
    assert "[参考记忆]" in user_message["content"]
    assert memory_text in user_message["content"]


def test_document_revisions_remain_immutable_and_export_does_not_grade(tmp_path):
    workspace = tmp_path / "workspace"
    output = workspace / "output/requirements.md"
    output.parent.mkdir(parents=True)
    folder = tmp_path / "audit"
    audit = RunAudit(workspace, folder, "reqdoc_generation", "Q")
    output.write_text("first revision")
    audit.capture(10, "tool.end", tool_call_id="call-1")
    output.write_text("second revision")
    audit.capture(20, "run.end")
    result = export_evidence(folder, {"status": "done", "seconds": 20})
    snapshots = result["snapshots"]
    for expected, snap in zip([b"first revision", b"second revision"], snapshots, strict=True):
        digest = snap["files"]["output/requirements.md"]
        assert digest == hashlib.sha256(expected).hexdigest()
        assert (folder / "blobs" / digest).read_bytes() == expected
    assert result["review_status"] == "pending"
    assert snapshots[0]["tool_call_id"] == "call-1"
    assert "latency" not in result and "success_rate" not in result
    assert not (folder / "grade.json").exists()
    assert export_evidence(folder, result["statistics"]) == result


def test_capture_errors_are_retained_for_the_reviewer(tmp_path):
    audit = RunAudit(tmp_path / "workspace", tmp_path / "audit", "reqdoc_generation", "Q")
    (audit.workspace / "output").mkdir(parents=True)
    target = tmp_path / "outside.md"
    target.write_text("external contents")
    (audit.workspace / "output/requirements.md").symlink_to(target)
    audit.capture(1, "run.end")
    # Capture errors remain visible instead of becoming business failures.
    evidence = export_evidence(audit.folder, {"seconds": 1})
    assert evidence["snapshots"][0]["capture_error"]["type"] == "ValueError"
    assert "symlink" in evidence["snapshots"][0]["capture_error"]["message"]
    assert evidence["review_status"] == "pending"


async def test_chat_exports_evidence_and_has_no_grading_endpoint(chat):
    from .chat_model_support import NoToolModel
    from .test_chat_api import parse_events

    client, runtime = chat
    runtime.model = NoToolModel()
    session = await client.post(
        "/api/sessions",
        json={"experiment_id": "office-auto--ppt_update--Q", "execution": {"mode": "baseline"}},
    )
    sid = session.json()["session_id"]
    response = await client.post("/api/chat", json={"session_id": sid, "message": "done"})
    events = parse_events(response.text)
    rid = next(data["run_id"] for event, data in events if event == "start")
    url = f"/api/sessions/{sid}/runs/{rid}/benchmark"
    result = await client.get(url + "/evidence")
    assert result.status_code == 200
    assert result.json()["review_status"] == "pending"
    assert len(result.json()["snapshots"]) >= 2
    assert "success_rate" not in result.json()
    assert (await client.post(url)).status_code == 404
    assert (await client.get(url + "/evidence")).json() == result.json()
    plain = await client.post("/api/sessions", json={"execution": {"mode": "baseline"}})
    plain_id = plain.json()["session_id"]
    response = await client.post("/api/chat", json={"session_id": plain_id, "message": "done"})
    plain_rid = next(d["run_id"] for e, d in parse_events(response.text) if e == "start")
    assert (
        await client.get(f"/api/sessions/{plain_id}/runs/{plain_rid}/benchmark/evidence")
    ).status_code == 404
