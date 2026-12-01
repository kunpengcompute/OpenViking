# SPDX-License-Identifier: AGPL-3.0

import json
import os
from pathlib import Path

from openai import OpenAI

run = Path(os.environ["RUN_ROOT"])
config = json.loads((run / "ov.conf").read_text(encoding="utf-8"))
llm = config["vlm"]
embedding = config["embedding"]["dense"]

llm_client = OpenAI(base_url=llm["api_base"], api_key=llm["api_key"], timeout=120)
answer = llm_client.chat.completions.create(
    model=llm["model"],
    messages=[{"role": "user", "content": "Reply with OK."}],
    max_tokens=8,
)
if not answer.choices:
    raise SystemExit("LLM smoke test未返回结果")

embedding_client = OpenAI(base_url=embedding["api_base"], api_key=embedding["api_key"], timeout=120)
try:
    vector = embedding_client.embeddings.create(
        model=embedding["model"], input="embedding smoke test", dimensions=embedding["dimension"]
    )
except Exception:
    vector = embedding_client.embeddings.create(
        model=embedding["model"], input="embedding smoke test"
    )
actual = len(vector.data[0].embedding)
if actual != embedding["dimension"]:
    raise SystemExit(f"Embedding维度不匹配：期望{embedding['dimension']}，实际{actual}")
print("模型连接检查通过")
