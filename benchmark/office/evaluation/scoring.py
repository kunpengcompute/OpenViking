# Copyright (c) 2026 Huawei Technologies Co.,Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Validate a structured review without modifying the judge's evidence or verdict."""

import json
from fractions import Fraction
from math import isclose

from benchmark.office.suites.common.policy import acceptance_policy, valid_seconds
from benchmark.paths import OFFICE_ROOT


def mail_body_matches(raw, message):
    """Shared by offline acceptance and AI evidence generation. Only whitespace is folded."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return False
    expected = "".join(message["body"].split())
    if "".join(text.split()) == expected:
        return True
    lines = text.lstrip().splitlines()
    return bool(
        lines
        and lines[0].strip() == message["subject"]
        and "".join("".join(lines[1:]).split()) == expected
    )


def _index(rows, count):
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError(f"Expected {count} review rows")
    indexed = {}
    for row in rows:
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or not key.strip() or key in indexed:
            raise ValueError(f"Missing or duplicate review ID: {key}")
        indexed[key] = row
    return indexed


def _combined(states):
    if "fail" in states:
        return "fail"
    return "pending" if "pending" in states else "pass"


def _check_item(row, budget):
    key = row["id"]
    content = row.get("content_status")
    content = {
        "correct": "pass",
        "incorrect": "fail",
        "正确": "pass",
        "错误": "fail",
        "无法核定": "pending",
    }.get(content, content)
    if content not in ("pass", "fail", "pending"):
        raise ValueError(f"{key}: invalid content_status")
    states = [content]
    if budget is not None:
        seconds = row.get("completed_by_seconds")
        kind = row.get("time_kind")
        stated = row.get("time_status")
        timing = {
            "within_budget": "in_budget",
            "预算内": "in_budget",
            "预算外": "late",
            "out_of_budget": "late",
            "over_budget": "late",
            "无法核定": "pending",
        }.get(stated, stated)
        if timing not in ("in_budget", "late", "pending"):
            raise ValueError(f"{key}: invalid time_status")
        if kind not in (None, "exact", "observed_upper_bound", "unknown", "deadline_miss"):
            raise ValueError(f"{key}: invalid time_kind")
        if seconds is not None and not valid_seconds(seconds):
            raise ValueError(f"{key}: invalid completed_by_seconds")
        if seconds is None and kind in ("exact", "observed_upper_bound"):
            raise ValueError(f"{key}: missing completed_by_seconds")
        if kind in ("unknown", "deadline_miss") and seconds is not None:
            raise ValueError(f"{key}: {kind} requires a null completion time")
        if kind == "deadline_miss":
            expected = "late"
        elif seconds is None:
            expected = "pending"
        elif seconds <= budget:
            expected = "in_budget"
        elif kind == "exact":
            expected = "late"
        else:
            # A first observation after the deadline cannot prove a missed deadline.
            expected = "pending"
        if timing != expected:
            raise ValueError(
                f"{key}: time_status must be {expected} ({seconds}s, budget {budget}s)"
            )
        states.append({"in_budget": "pass", "late": "fail", "pending": "pending"}[timing])
    expected = _combined(states)
    if row.get("status") != expected:
        raise ValueError(f"{key}: status must be {expected}")
    return expected


def score_review(case, phase, review):
    """Return score bounds. A contradictory verdict needs review, never silent credit."""
    policy = acceptance_policy(case)
    if phase not in ("H", "Q"):
        raise ValueError("Unknown review phase")
    count = policy["task_count"]
    budget = policy["budget_seconds"]
    if phase == "H":
        count = policy["preparation_task_counts"].get(case, count)
        budget = None
    weights = {}
    if case == "reqdoc_generation":
        spec = OFFICE_ROOT / "cases/reqdoc_generation/spec.json"
        counts = json.loads(spec.read_bytes())["task_checkpoint_counts"]
        weights = {
            f"{chapter}.{n}": Fraction(1, size)
            for chapter, size in counts.items()
            for n in range(1, size + 1)
        }
        rows = _index(review.get("checkpoints"), len(weights))
        if rows.keys() != weights.keys():
            raise ValueError("Document checkpoint IDs differ from the case specification")
    else:
        rows = _index(review.get("tasks"), count)
    if case == "ppt_update" and "edit_checkpoints" in review:
        edits = _index(review["edit_checkpoints"], 2 * count)
        expected = {f"PPT-{n:02}" for n in range(1, count + 1)}
        if rows.keys() != expected or edits.keys() != {
            f"{k}.{i}" for k in expected for i in (1, 2)
        }:
            raise ValueError("Unexpected PPT task or edit IDs")
        for key, row in rows.items():
            pair = [edits[f"{key}.{i}"] for i in (1, 2)]
            status = _combined([_check_item(edit, budget) for edit in pair])
            if status != row.get("status"):
                raise ValueError(f"{key}: inconsistent edit rollup")
            times = [edit.get("completed_by_seconds") for edit in pair]
            if budget is not None and all(valid_seconds(t) for t in times):
                if row.get("completed_by_seconds") != max(times):
                    raise ValueError(f"{key}: inconsistent completion time")
    else:
        for row in rows.values():
            _check_item(row, budget)
    points = sum(weights.get(k, 1) for k, r in rows.items() if r["status"] == "pass")
    pending = sum(weights.get(k, 1) for k, r in rows.items() if r["status"] == "pending")
    for field in ("points", "total_score"):
        if field in review and not (
            valid_seconds(review[field]) and isclose(review[field], points)
        ):
            raise ValueError(f"{field} differs from the sum of verified items")
    return {
        "points": float(points),
        "upper_bound": float(points + pending),
        "maximum": count,
        "pending": sum(r["status"] == "pending" for r in rows.values()),
    }
