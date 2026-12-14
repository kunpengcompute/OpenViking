"""Verify downloaded mail bodies and completion times from local run evidence."""

import argparse
import json
import re
from functools import cache
from hashlib import sha256
from pathlib import Path

from benchmark.office.evaluation.collect import component
from benchmark.office.evaluation.scoring import mail_body_matches
from benchmark.office.suites.common.policy import valid_seconds


def _stable_time(snapshots, matches):
    time = None
    for snapshot in reversed(snapshots):
        if not matches(snapshot):
            break
        if valid_seconds(snapshot.get("elapsed_seconds")):
            time = snapshot["elapsed_seconds"]
    return time


def review(run_dir: Path, chat_data: Path) -> dict:
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    evidence = json.loads((run_dir / "evidence.json").read_text(encoding="utf-8"))
    phase = evidence["phase"]
    manifest = evidence["manifest"]
    snapshots = evidence["snapshots"]
    session_id, run_id = result["session_id"], result["run_id"]
    if result["case"] != "mail" or manifest["case"] != result["case"]:
        raise ValueError("Expected a mail run")
    if result["phase"] != manifest["phase"] or phase != manifest["phase"]:
        raise ValueError("Mail evidence does not match the run phase")
    if not component(session_id) or not component(run_id):
        raise ValueError("Invalid mail run identity")
    if not snapshots or snapshots[-1]["event"] != "run.end":
        raise ValueError("The terminal mail evidence is missing")
    artifacts = chat_data / "artifacts" / session_id / run_id
    blobs = chat_data / "benchmark" / session_id / run_id / "blobs"
    targets = {target["filename"]: target["message"] for target in manifest["reference"]["targets"]}
    if any(not re.fullmatch(r"[a-zA-Z0-9_-]+\.txt", name) for name in targets):
        raise ValueError("Invalid mail output filename")
    budget = manifest["acceptance_policy"]["budget_seconds"] if phase == "Q" else None
    files = []
    final_digests = {}

    for name, target in targets.items():
        path = artifacts / name
        published = snapshots[-1].get("published", {}).get(name)
        raw = path.read_bytes() if path.is_file() else None
        digest = sha256(raw).hexdigest() if raw is not None else None
        if raw is None or published is None:
            status = "missing"
        elif digest != published:
            status = "unverified"
        else:
            status = "correct" if mail_body_matches(raw, target) else "wrong"
        time = None
        if status == "correct":
            final_digests[name] = digest
            time = _stable_time(
                snapshots,
                lambda row, name=name, digest=digest: row.get("published", {}).get(name) == digest,
            )
        if budget is None:
            budget_status = None
        elif status in {"missing", "wrong"}:
            budget_status = "fail"
        elif time is not None and time <= budget:
            budget_status = "pass"
        else:
            budget_status = "unknown"
        files.append(
            {
                "filename": name,
                "content_status": status,
                "sha256": digest,
                "published_seconds": time,
                "budget_status": budget_status,
            }
        )

    @cache
    def written_correct(name, digest):
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            return False
        path = blobs / digest
        if not path.is_file():
            return False
        raw = path.read_bytes()
        return sha256(raw).hexdigest() == digest and mail_body_matches(raw, targets[name])

    written = _stable_time(
        snapshots,
        lambda row: all(
            written_correct(name, row.get("files", {}).get(f"output/{name}")) for name in targets
        ),
    )
    published = (
        max(item["published_seconds"] for item in files)
        if len(final_digests) == len(targets)
        and all(item["published_seconds"] is not None for item in files)
        else None
    )
    seconds = result["statistics"].get("seconds")
    return {
        "case": result["case"],
        "phase": phase,
        "run_id": run_id,
        "budget_seconds": budget,
        "content_correct": len(final_digests),
        "passed_within_budget": (
            sum(item["budget_status"] == "pass" for item in files) if budget is not None else None
        ),
        "all_written_seconds": written,
        "all_published_seconds": published,
        "seconds_after_writes": round(seconds - written, 3)
        if valid_seconds(seconds) and written is not None
        else None,
        "seconds_after_publication": round(seconds - published, 3)
        if valid_seconds(seconds) and published is not None
        else None,
        "files": files,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--chat-data", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(review(args.run, args.chat_data), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
