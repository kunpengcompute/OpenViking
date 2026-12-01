# SPDX-License-Identifier: AGPL-3.0

import json
import os
import platform
import subprocess
from datetime import datetime
from pathlib import Path


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value or value == "replace-me" or "your-" in value:
        raise SystemExit(f"config.env未填写：{name}")
    return value


def memory_section() -> dict:
    """Emit memory.extraction_output_format only for versions that define it.

    v0.4.15 / v0.4.17.1 MemoryConfig uses extra=forbid and lacks this field, so
    including it makes the server exit with "Unknown config field". Those
    versions only implement the legacy JSON protocol, which is equivalent to
    extraction_output_format="json" on v0.4.21+. On versions that do define the
    field we keep "json" so all measured versions share the same extraction
    protocol as the baseline.
    """
    try:
        import importlib.util

        spec = importlib.util.find_spec("openviking_cli.utils.config.memory_config")
        if spec and spec.origin:
            with open(spec.origin, encoding="utf-8") as fh:
                if "extraction_output_format" not in fh.read():
                    return {}
            return {"extraction_output_format": "json"}
    except Exception:
        pass
    return {"extraction_output_format": "json"}


run = Path(required("RUN_ROOT")).resolve()
port = int(os.environ.get("SERVICE_PORT", "1966"))
llm_base = required("LLM_BASE_URL").rstrip("/")
llm_key = required("LLM_API_KEY")
llm_model = required("LLM_MODEL")
embedding_base = required("EMBEDDING_BASE_URL").rstrip("/")
embedding_key = required("EMBEDDING_API_KEY")
embedding_model = required("EMBEDDING_MODEL")
embedding_dimension = int(required("EMBEDDING_DIMENSION"))
embedding_input = os.environ.get("EMBEDDING_INPUT", "text").strip().lower()
if embedding_input not in {"text", "multimodal"}:
    raise SystemExit("EMBEDDING_INPUT只能是text或multimodal")

for name in ["raw", "metrics", "logs", "reports", "workspace"]:
    (run / name).mkdir(parents=True, exist_ok=True)

config = {
    "server": {"host": "127.0.0.1", "port": port},
    "storage": {"workspace": str(run / "workspace")},
    "memory": memory_section(),
    "embedding": {
        "dense": {
            "provider": "openai",
            "api_base": embedding_base,
            "api_key": embedding_key,
            "model": embedding_model,
            "dimension": embedding_dimension,
            "input": embedding_input,
        },
        "allow_metadata_override": True,
    },
    "vlm": {
        "provider": "openai",
        "api_base": llm_base,
        "api_key": llm_key,
        "model": llm_model,
        "temperature": 0.1,
        "max_retries": 3,
    },
    "log": {"level": "INFO", "output": "file", "rotation": False},
}
(run / "ov.conf").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

cpu = ""
try:
    cpu = subprocess.check_output(["lscpu"], text=True, errors="replace")
except Exception:
    pass
cpu_fields = {}
for line in cpu.splitlines():
    if ":" in line:
        key, value = line.split(":", 1)
        cpu_fields[key.strip().lower()] = value.strip()
cpu_model = cpu_fields.get("model name", "")
if not cpu_model or cpu_model == "-":
    cpu_model = cpu_fields.get("bios model name", "") or platform.processor()
env = {
    "measured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    "hostname": platform.node(),
    "system": platform.system(),
    "release": platform.release(),
    "platform": platform.platform(),
    "machine": platform.machine(),
    "cpu_model": cpu_model,
    "cpu_count": os.cpu_count(),
    "python": platform.python_version(),
    "memory_bytes": None,
    "openviking_version": os.environ.get("OPENVIKING_VERSION_LABEL", "unknown"),
    "source_commit": os.environ.get("OPENVIKING_SOURCE_COMMIT", "unknown"),
    "llm_model": llm_model,
    "embedding_model": embedding_model,
    "embedding_dimension": embedding_dimension,
    "embedding_input": embedding_input,
    "service_port": port,
    "search_concurrency": int(os.environ.get("SEARCH_CONCURRENCY", "4")),
    "qa_concurrency": int(os.environ.get("QA_CONCURRENCY", "8")),
    "token_concurrency": int(os.environ.get("TOKEN_CONCURRENCY", "4")),
    "judge_concurrency": int(os.environ.get("JUDGE_CONCURRENCY", "8")),
    "request_timeout": int(os.environ.get("REQUEST_TIMEOUT", "600")),
}
try:
    import psutil

    env["memory_bytes"] = psutil.virtual_memory().total
except Exception:
    env["memory_bytes"] = None
(run / "metrics" / "env_info.json").write_text(
    json.dumps(env, ensure_ascii=False, indent=2), encoding="utf-8"
)

safe = {
    "llm": {"base_url": llm_base, "model": llm_model, "api_key": "<redacted>"},
    "embedding": {
        "base_url": embedding_base,
        "model": embedding_model,
        "dimension": embedding_dimension,
        "input": embedding_input,
        "api_key": "<redacted>",
    },
}
(run / "metrics" / "config_snapshot.json").write_text(
    json.dumps(safe, ensure_ascii=False, indent=2), encoding="utf-8"
)
