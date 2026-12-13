"""Load the frozen synthetic mailboxes and their exact export targets."""

import json
from pathlib import Path

VERSION = "office-mail-h3-q6-v2"
ROOT = Path(__file__).resolve().parent
SNAPSHOTS = {"H": "history", "Q": "target"}


def _load(phase):
    if phase not in SNAPSHOTS:
        raise ValueError("phase must be H or Q")
    return json.loads((ROOT / f"{phase}.json").read_text(encoding="utf-8"))


def phase_rows(phase):
    return _load(phase)["messages"]


def fixture(recipient, phase):
    data = _load(phase)
    return {
        "fixture_id": data["fixture_id"],
        "recipient": recipient,
        "messages": data["messages"],
        "snapshots": {SNAPSHOTS[phase]: [message["id"] for message in data["messages"]]},
    }


def goals(phase):
    data = _load(phase)
    messages = {message["id"]: message for message in data["messages"]}
    return [
        {
            "id": target["id"],
            "filename": target["filename"],
            "message": messages[target["message_id"]],
        }
        for target in data["targets"]
    ]
