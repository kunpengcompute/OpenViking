# SPDX-License-Identifier: AGPL-3.0

"""Count final stored memory documents using a reproducible local tokenizer."""

import csv
import hashlib
import json
import os
import statistics
import tarfile
from pathlib import Path

import tiktoken

RUN = Path(os.environ["RUN_ROOT"])
archive = RUN / "raw/sample0-memories.tar.gz"
memory_root = RUN / "workspace/viking/default/user/sample_0/memories"
if memory_root.is_dir():
    with tarfile.open(archive, "w:gz") as snapshot:
        for path in sorted(memory_root.rglob("*")):
            if path.is_file():
                snapshot.add(path, arcname=path.relative_to(memory_root))
os.environ["TIKTOKEN_CACHE_DIR"] = str(Path(__file__).resolve().parents[1] / "assets/tiktoken")
encoder = tiktoken.get_encoding("cl100k_base")
rows = []
with tarfile.open(archive) as source:
    for item in source:
        if not item.isfile():
            continue
        path = Path(item.name)
        data = source.extractfile(item).read()
        if path.suffix != ".md":
            raise ValueError(f"Unclassified memory file: {path}")
        kind = "directory_summary" if path.name in (".abstract.md", ".overview.md") else "memory"
        text = data.decode("utf-8")
        rows.append(
            {
                "path": path.as_posix(),
                "category": path.parts[0],
                "kind": kind,
                "tokens": len(encoder.encode(text, disallowed_special=())),
                "chars": len(text),
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
rows.sort(key=lambda row: row["path"])
memories = [r for r in rows if r["kind"] == "memory"]
summaries = [r for r in rows if r["kind"] == "directory_summary"]


def stats(items):
    values = sorted(r["tokens"] for r in items)
    return {
        "count": len(values),
        "total_tokens": sum(values),
        "mean_tokens": statistics.mean(values) if values else 0,
        "median_tokens": statistics.median(values) if values else 0,
        "min_tokens": min(values, default=0),
        "max_tokens": max(values, default=0),
    }


result = {
    "scope": "viking://user/sample_0/memories",
    "unit": "one final Markdown memory file",
    "tokenizer": f"tiktoken {tiktoken.__version__} / cl100k_base",
    "token_scope": "Full UTF-8 Markdown content, including headings and embedded metadata",
    "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
    "memories": stats(memories),
    "directory_summaries": stats(summaries),
    "all_markdown": stats(rows),
    "categories": {
        c: stats([r for r in memories if r["category"] == c])
        for c in sorted({r["category"] for r in memories})
    },
}
(RUN / "metrics/memory_inventory.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
)
with (RUN / "metrics/memory_inventory.csv").open("w", encoding="utf-8-sig", newline="") as f:
    writer = csv.DictWriter(
        f, fieldnames=["path", "category", "kind", "tokens", "chars", "bytes", "sha256"]
    )
    writer.writeheader()
    writer.writerows(rows)
print(json.dumps(result, ensure_ascii=False, indent=2))
