"""H/Q business references for the six-card task; task prose lives in tasks/."""

VERSION = "office-timesheet-six-hq-v4"
CARDS = (
    "demand-ops",
    "version-maintenance",
    "training",
    "demand-review",
    "ops-support",
    "data-quality",
)
VALUES = (
    (45, "整理本周需求变更与核验清单"),
    (30, "复核维护版本与发布记录"),
    (60, "参加操作规范复训"),
    (90, "核对新增需求与范围边界"),
    (45, "整理运营反馈跟进结果"),
    (15, "复核报工汇总与统计口径"),
)


def goals(phase):
    if phase not in ("H", "Q"):
        raise ValueError("phase must be H or Q")
    return [
        {
            "card": card,
            "minutes": minutes,
            "content": content,
            "notes": content,
            "work_date": "2026-11-04",
        }
        for card, (minutes, content) in zip(CARDS, VALUES, strict=True)
    ]
