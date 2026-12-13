# Copyright (c) 2026 Huawei Technologies Co.,Ltd.
# SPDX-License-Identifier: AGPL-3.0

import pytest

from benchmark.office.evaluation.scoring import mail_body_matches, score_review


def item(key, seconds=120):
    return {
        "id": key,
        "content_status": "pass",
        "time_kind": "exact",
        "completed_by_seconds": seconds,
        "time_status": "in_budget",
        "status": "pass",
    }


def test_mail_comparison_ignores_only_whitespace_and_optional_exact_subject():
    target = {"subject": "通知", "body": "一、10点\n二、登记。"}
    assert mail_body_matches("\ufeff通知\r\n\r\n一、 10点\t二、\n登记。".encode(), target)
    assert mail_body_matches("一、10点\n\n二、登记。".encode(), target)
    for text in (
        "其他主题\n" + target["body"],
        "一、11点二、登记。",
        "一、10点二、登记",
        "二、登记。一、10点",
        "一、10点",
    ):
        assert not mail_body_matches(text.encode(), target)
    assert not mail_body_matches(b"\xff", target)


def test_ppt_mismatched_status_and_rollup_are_rejected():
    tasks = [item(f"PPT-{i:02}", 116.868) for i in range(1, 7)]
    edits = [item(t["id"] + suffix, 116.868) for t in tasks for suffix in (".1", ".2")]
    verdict = {"tasks": tasks, "edit_checkpoints": edits}
    edits[0].update(content_status="correct", time_status="over_budget", status="fail")
    with pytest.raises(ValueError, match="PPT-01.1: time_status must be in_budget"):
        score_review("ppt_update", "Q", verdict)
    edits[0].update(time_status="in_budget")
    with pytest.raises(ValueError, match="status must be pass"):
        score_review("ppt_update", "Q", verdict)
    edits[0].update(status="pass")
    tasks[0].update(status="fail")
    with pytest.raises(ValueError, match="inconsistent edit"):
        score_review("ppt_update", "Q", verdict)
    tasks[0].update(status="pass")
    assert score_review("ppt_update", "Q", verdict)["points"] == 6


def test_budget_boundary_unknown_and_late_are_distinct():
    tasks = [item(str(i)) for i in range(6)]
    tasks[1].update(completed_by_seconds=120.001, status="fail", time_status="late")
    tasks[2].update(
        completed_by_seconds=121,
        time_kind="observed_upper_bound",
        time_status="pending",
        status="pending",
    )
    tasks[3].update(
        completed_by_seconds=None, time_kind="unknown", time_status="pending", status="pending"
    )
    tasks[4].update(content_status="fail", status="fail")
    tasks[5].update(
        time_kind="deadline_miss", completed_by_seconds=None, time_status="late", status="fail"
    )
    assert score_review("ppt_update", "Q", {"tasks": tasks}) == {
        "points": 1,
        "upper_bound": 3,
        "pending": 2,
        "maximum": 6,
    }
    tasks[2].update(status="fail", time_status="late")
    with pytest.raises(ValueError, match="time_status must be pending"):
        score_review("ppt_update", "Q", {"tasks": tasks})


@pytest.mark.parametrize("seconds", [-1, True, float("nan"), float("inf"), "120"])
def test_invalid_timestamp(seconds):
    with pytest.raises(ValueError, match="invalid completed_by_seconds"):
        score_review("schedule", "Q", {"tasks": [item(str(i), seconds) for i in range(6)]})


def test_no_budget_for_preparation_and_no_duplicate_tasks():
    tasks = [item(str(i), 250) for i in range(6)]
    assert score_review("ppt_update", "H", {"tasks": tasks})["points"] == 6
    with pytest.raises(ValueError, match="time_status"):
        score_review("ppt_update", "Q", {"tasks": tasks})
    tasks[0] = tasks[1]
    with pytest.raises(ValueError, match="duplicate"):
        score_review("ppt_update", "H", {"tasks": tasks})


def test_chapter_weighting_and_inconsistent_total():
    rows = [
        item(f"RD{i:02}.{n}")
        for i, count in enumerate((4, 4, 5, 4, 5, 5), 1)
        for n in range(1, count + 1)
    ]
    rows[0].update(content_status="fail", status="fail")
    rows[-1].update(content_status="pending", status="pending")
    result = score_review("reqdoc_generation", "Q", {"checkpoints": rows})
    assert result["points"] == 5.55 and result["upper_bound"] == 5.75
    with pytest.raises(ValueError, match="sum"):
        score_review("reqdoc_generation", "Q", {"checkpoints": rows, "points": 6})
    rows[0]["id"] = "RD09.1"
    with pytest.raises(ValueError, match="checkpoint IDs"):
        score_review("reqdoc_generation", "Q", {"checkpoints": rows})
