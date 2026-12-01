# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

import json
import os
import tempfile
from pathlib import Path

import openviking.storage.vectordb.engine as engine
from openviking.storage.vectordb.collection.local_collection import (
    get_or_create_local_collection,
)
from openviking.storage.vectordb.utils.str_to_uint64 import str_to_uint64

run = Path(os.environ["RUN_ROOT"])
ids = []
candidate = 0
while len(ids) < 32:
    value = f"kunpeng920-linux-hash-probe-{candidate}"
    if str_to_uint64(value) > 2**63 - 1:
        ids.append(value)
    candidate += 1

with tempfile.TemporaryDirectory(prefix="openviking-vector-smoke-") as workspace:
    collection = get_or_create_local_collection(
        meta_data={
            "CollectionName": "vector_smoke",
            "Fields": [
                {"FieldName": "id", "FieldType": "string", "IsPrimaryKey": True},
                {"FieldName": "vector", "FieldType": "vector", "Dim": 32},
                {"FieldName": "name", "FieldType": "string"},
            ],
        },
        path=workspace,
    )
    rows = []
    for index, item_id in enumerate(ids):
        vector = [0.0] * 32
        vector[index] = 1.0
        rows.append({"id": item_id, "vector": vector, "name": item_id})

    upserted = collection.upsert_data(rows)
    collection.create_index(
        "vector_smoke_index",
        {
            "IndexName": "vector_smoke_index",
            "VectorIndex": {"IndexType": "flat", "Distance": "l2"},
        },
    )
    searched = collection.search_by_vector(
        "vector_smoke_index", dense_vector=rows[0]["vector"], limit=len(rows)
    )
    fetched = collection.fetch_data(ids)
    result = {
        "engine_variant": engine.ENGINE_VARIANT,
        "available_engine_variants": list(engine.AVAILABLE_ENGINE_VARIANTS),
        "hash_count": len(ids),
        "hash_min": min(str_to_uint64(value) for value in ids),
        "hash_max": max(str_to_uint64(value) for value in ids),
        "upsert_count": len(upserted.ids),
        "search_count": len(searched.data),
        "fetch_count": len(fetched.items),
        "top_result_matches": bool(searched.data and searched.data[0].id == ids[0]),
    }
    collection.drop()

expected = len(ids)
if not (
    result["upsert_count"] == expected
    and result["search_count"] == expected
    and result["fetch_count"] == expected
    and result["top_result_matches"]
):
    raise SystemExit(f"本地向量链路自检失败：{result}")

(run / "metrics" / "vector_smoke.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
)
print("本地向量写入、检索、回读和64位hash自检通过")
