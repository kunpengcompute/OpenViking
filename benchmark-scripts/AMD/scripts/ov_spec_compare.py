#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0

"""OpenViking v0.5.0 container spec comparison: 48T64G vs 48T96G.

与 950 套件同流程：镜像直接由 build_context/ 构建，运行数据落 runtime/runs/，
分析报告落 runtime/reports/<规格>_<时间戳>/。Flow per spec:
  docker run ov-benchmark:0.5.0-amd with
      --cpuset-cpus 0-23,192-215 --cpuset-mems 0   (48T = full node-0 SMT span)
      --memory <64g|96g>                            (the only variable)
  -> telemetry lands on a host bind mount
  -> scripts/analyze.py computes latency.json (write 7-group report口径,
     search server-side 5-item口径)
  -> 与 950 相同的两份报告（本地写入检索各阶段报告 / 容器绑核性能报告）
     写入 runtime/reports/<规格>_<时间戳>/

A 1-session smoke container validates the image before the full runs.
"""

from __future__ import annotations

import json
import os
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

# 包根目录：AMD/（脚本位于 AMD/scripts/）；与 950 一致，包自包含，
# 运行数据固定写入 <包目录>/runtime/。
PKG = Path(__file__).resolve().parents[1]
if not (PKG / "build_context" / "kit").is_dir():
    raise SystemExit(
        f"未定位到评测包（{PKG} 下缺少 build_context/kit）。\n请从包根目录运行：bash run_all.sh"
    )

KIT = PKG / "build_context" / "kit"
RUNS = PKG / "runtime" / "runs"
BISECT = PKG / "scripts"
REPORTS = PKG / "runtime" / "reports"
CONFIG = PKG / "config" / "config.env"
# 容器规格定型 48T96G：默认只跑 96G；
# 如需复现历史双规格对比，用 OV_SPECS=64g,96g 覆盖。
SPECS = [s for s in os.environ.get("OV_SPECS", "96g").split(",") if s]
# PR2520 RAGFS 读缓存轮：OV_CACHE_REDIS_URL 非空时向容器转发（runner 向 ov.conf
# 注入顶层 cache 段 + cachefs.backend=cache，默认关闭与定型基线一致）；
# OV_ROUND_TAG 给运行目录/报告目录加后缀（如 _opt4），避免覆盖已定型报告。
ROUND_TAG = os.environ.get("OV_ROUND_TAG", "")
CACHE_URL = os.environ.get("OV_CACHE_REDIS_URL", "")
IMAGE = os.environ.get("OV_IMAGE", "ov-benchmark:0.5.0-amd")
# 多版本支持：OV_VERSION 影响镜像名、容器内版本标签与 OV_REANALYZE 的运行目录筛选。
OV_VERSION = os.environ.get("OV_VERSION", "0.5.0")
CPUS = "0-23,192-215"
NUMA_NODE = "0"
MEMOS_SPEC_PID_FILE = None  # resolved at runtime
RUNS.mkdir(parents=True, exist_ok=True)
REPORTS.mkdir(parents=True, exist_ok=True)
LOG = RUNS / "ov_spec_compare.log"

sys.path.insert(0, str(BISECT))
import analyze  # noqa: E402  (scripts/analyze.py, 新版口径)

# 写入 7 组（报告口径，build_compare_md._report_group_vals 同式）
_EXTRACT_KEYS = [
    "extract.long_term.prompt_schema",
    "extract.long_term.json_parse",
    "extract.long_term.resolve_operations",
    "extract.long_term.existing_check",
    "extract.long_term.patch_validate",
    "extract.long_term.finalize",
]
W_GROUPS = [
    "提交准备",
    "归档摘要(本地)",
    "长期记忆准备",
    "记忆抽取(本地)",
    "流式合并(本地)",
    "长期记忆收尾",
    "关系与提交",
]
S_GROUPS = ["查询准备", "向量召回", "结果处理", "正文读取（AGFS）", "正文读取（服务处理）"]


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def docker(*args: str, check: bool = True) -> str:
    # 直接使用当前 shell 的 docker（运行前先进入 rootless docker 环境）
    result = subprocess.run(
        ["bash", "-c", "exec docker " + " ".join(args)],
        capture_output=True,
        text=True,
    )
    if check and result.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args)} failed: {result.stderr[-2000:]}")
    return result.stdout


def assert_image_runner_fresh() -> None:
    """跑容器前校验镜像内 runner 与 build_context/container_run.sh 一致（md5）。

    5 项数据依赖 runner 的 QA 块，而 runner 是构建时 COPY 进镜像的（非挂载）——
    修改后忘记重建镜像会导致全量跑静默丢 5 项原料；守卫把它变成启动即失败。"""
    host_runner = PKG / "build_context" / "container_run.sh"
    host_md5 = subprocess.run(
        ["md5sum", str(host_runner)], capture_output=True, text=True
    ).stdout.split()[0]
    img_md5 = docker("run", "--rm", IMAGE, "md5sum", "/usr/local/bin/container_run.sh").split()[0]
    if host_md5 != img_md5:
        raise RuntimeError(
            f"镜像 {IMAGE} 内的 container_run.sh (md5 {img_md5}) 与当前脚本 "
            f"(md5 {host_md5}) 不一致——QA/5 项数据依赖 runner 的 QA 块。"
            f"请先重建镜像：REBUILD=1 bash run_all.sh"
        )


def wait_memos_spec() -> None:
    log("waiting for MemOS spec comparison (spec_memory_compare.py) to finish")
    # 注意：pgrep 模式用 [e] 括号技巧避免匹配到执行 pgrep 的 bash 自身
    while True:
        r = subprocess.run(
            ["bash", "-c", "pgrep -f 'spec_memory_compar[e].py' || true"],
            capture_output=True,
            text=True,
        )
        if not r.stdout.strip():
            log("MemOS spec comparison finished")
            return
        time.sleep(60)


def run_container(tag: str, cap: str | None, host_dir: Path, smoke: bool) -> None:
    assert_image_runner_fresh()
    host_dir.mkdir(parents=True, exist_ok=True)
    name = f"ov{OV_VERSION.replace('.', '')}-{tag}"
    cmd = [
        "docker",
        "run",
        "--name",
        name,
        "--cpuset-cpus",
        CPUS,
        "--cpuset-mems",
        NUMA_NODE,
    ]
    if cap:
        cmd += ["--memory", cap]
    cmd += [
        "-v",
        f"{host_dir}:/run_root",
        "-v",
        f"{CONFIG}:/kit_config/config.env:ro",
        "-v",
        f"{KIT / 'package.env'}:/kit_config/package.env:ro",
        "-e",
        f"SPEC_TAG={tag}",
        "-e",
        "RUN_ROOT=/run_root",
        "-e",
        f"OV_PIN_CPUS={CPUS}",
    ]
    if os.environ.get("OV_NO_QA"):
        cmd += ["-e", "OV_NO_QA=1"]
    if CACHE_URL:
        cmd += ["-e", f"OV_CACHE_REDIS_URL={CACHE_URL}"]
    if os.environ.get("OV_VERSION"):
        cmd += ["-e", f"OV_VERSION={os.environ['OV_VERSION']}"]
    if os.environ.get("OV_SOURCE_COMMIT"):
        cmd += ["-e", f"OV_SOURCE_COMMIT={os.environ['OV_SOURCE_COMMIT']}"]
    if smoke:
        cmd += ["-e", "OV_SMOKE_SESSIONS=1"]
    cmd += [IMAGE, "bash", "/usr/local/bin/container_run.sh"]
    log(f"docker run {name} (cap={cap or 'none'}, smoke={smoke})")
    clog = host_dir / "container.log"
    started = time.time()
    result = subprocess.run(
        ["bash", "-c", " ".join(cmd) + f" > {clog} 2>&1"],
        capture_output=True,
        text=True,
    )
    duration = time.time() - started
    log(
        f"container {name} exited code={result.returncode} after {duration / 60:.1f} min (log: {clog})"
    )
    if clog.exists():
        log("container.log tail:\n" + "\n".join(clog.read_text(errors="replace").splitlines()[-8:]))
    if result.returncode != 0:
        raise RuntimeError(f"container {name} failed (exit {result.returncode}); log: {clog}")
    # capture binding evidence before removing the container
    inspect = json.loads(docker("inspect", name))[0]["HostConfig"]
    evidence = {
        "tag": tag,
        "ov_version": OV_VERSION,
        "memory_cap": cap,
        "cpuset_cpus": inspect["CpusetCpus"],
        "cpuset_mems": inspect["CpusetMems"],
        "memory_bytes": inspect.get("Memory"),
        "cache_redis": CACHE_URL or None,
    }
    (host_dir / "container_evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    docker("rm", "-f", name, check=False)
    log(
        f"binding evidence: cpuset={evidence['cpuset_cpus']} mems={evidence['cpuset_mems']} memory={evidence['memory_bytes']}"
    )


def verify_run(host_dir: Path, smoke: bool) -> None:
    csv_path = host_dir / "metrics" / "import_success.csv"
    jl_path = host_dir / "metrics" / "search_telemetry_raw.jsonl"
    agfs = host_dir / "metrics" / "agfs_spans.jsonl"
    if not csv_path.exists() or not csv_path.stat().st_size:
        raise RuntimeError(f"import_success.csv missing/empty in {host_dir}")
    rows = 0
    if jl_path.exists():
        rows = sum(1 for _ in jl_path.open(encoding="utf-8"))
    # 真实绑核证据：容器内 sched_setaffinity 生效后 affinity.json 应为 validated
    # 且 runner 亲和性 = 48 CPU（node 0 全部 SMT 线程）
    aff_path = host_dir / "metrics" / "affinity.json"
    if not aff_path.exists():
        raise RuntimeError("affinity.json missing")
    aff = json.loads(aff_path.read_text(encoding="utf-8"))
    if not aff.get("validated"):
        raise RuntimeError(f"affinity validation failed: {aff.get('errors', [])[:3]}")
    runner_cpus = aff.get("runner_cpus", [])
    if len(runner_cpus) != 48:
        raise RuntimeError(
            f"runner affinity has {len(runner_cpus)} CPUs, expected 48 (real pin missing)"
        )
    if smoke:
        log(
            f"smoke run OK: telemetry rows={rows}, agfs={'yes' if agfs.exists() else 'no'}, pinned CPUs={len(runner_cpus)}"
        )
        return
    if rows != 152:
        raise RuntimeError(f"search telemetry rows={rows}, expected 152")
    if not agfs.exists():
        raise RuntimeError("agfs_spans.jsonl missing")
    # QA 产物校验（runner 默认跑 QA）：5 项明细的原料必须齐备
    qa_csv = host_dir / "metrics" / "qa_results.csv"
    if qa_csv.exists() and qa_csv.stat().st_size:
        import csv as _csv

        with qa_csv.open(encoding="utf-8-sig", newline="") as fh:
            qa_rows = list(_csv.DictReader(fh))
        if len(qa_rows) != 152:
            raise RuntimeError(f"qa_results.csv rows={len(qa_rows)}, expected 152")
        agfs_sum = host_dir / "metrics" / "agfs_summary.json"
        if agfs_sum.exists():
            reads = json.loads(agfs_sum.read_text(encoding="utf-8")).get("read_requests", [])
            if not reads:
                raise RuntimeError(
                    "agfs_summary.json has no read_requests (content.read spans missing)"
                )
        log(f"QA artifacts OK: 152 rows, read_requests={len(reads)}")
    else:
        if os.environ.get("OV_NO_QA"):
            log(
                "WARN qa_results.csv missing (OV_NO_QA=1 explicit skip) — 5-item md will be skipped"
            )
        else:
            raise RuntimeError(
                "qa_results.csv missing on a full run — QA 默认执行（5 项明细原料）；"
                "镜像 runner 过期请先 bash build_image.sh，否则为容器侧 QA 被意外跳过"
            )


def write_group_vals(s: dict) -> dict:
    st = s.get("write", {}).get("stages", {})
    dm = analyze._dm
    total = float(s.get("duration_ms", 0) or 0)
    qd, cp, par = dm(st, "queue_drain"), dm(st, "context_prepare"), dm(st, "parallel_extraction")
    commit_tail = max(total - cp - par - qd, 0.0)
    g = {
        "提交准备": cp,
        "归档摘要(本地)": dm(st, "archive_summary.input_prepare")
        + dm(st, "archive_summary.persist"),
        "长期记忆准备": dm(st, "long_term.default_files") + dm(st, "long_term.context_prepare"),
        "记忆抽取(本地)": sum(dm(st, k) for k in _EXTRACT_KEYS),
        "流式合并(本地)": dm(st, "long_term.streaming.route")
        + dm(st, "long_term.streaming.patch_merge"),
        "长期记忆收尾": dm(st, "long_term.memory_diff") + dm(st, "long_term.memory_diff_build"),
        "关系与提交": dm(st, "active_count_update") + commit_tail,
    }
    g["合计"] = sum(g.values())
    return g


def regen_reports(host_dir: Path) -> None:
    """宿主侧重新生成运行目录的 reports/（纯日志解析，与历史 _bisect 同形式）。

    build_reports.py 仅在 BUILD_REPORTS_FULL=1 时写《OpenViking性能分析报告.md》；
    容器内的收尾报告是补跑前的旧数据（或缺 FULL 文件），分析阶段一律在宿主重刷。
    """
    env = {
        **os.environ,
        "RUN_ROOT": str(host_dir),
        "BUILD_REPORTS_FULL": "1",
        "PYTHONPATH": str(KIT),
    }
    # memory_inventory.py 需要 tiktoken；用当前宿主 python3（缺依赖时按 best effort 跳过）
    # 它产出 memory_inventory.json 供 build_reports 生成《附录：最终记忆规模与Token量》
    result = subprocess.run(
        [sys.executable, str(KIT / "harness" / "memory_inventory.py")],
        cwd=str(KIT / "harness"),
        env=env,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        log(f"warning: memory_inventory.py failed (best effort): {result.stderr[-400:]}")
    else:
        log(f"memory_inventory.json regenerated in {host_dir / 'metrics'}")
    for script in ("agfs_report.py", "build_reports.py"):
        result = subprocess.run(
            [sys.executable, str(KIT / "harness" / script)],
            cwd=str(KIT / "harness"),
            env=env,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            log(f"warning: {script} regeneration failed (best effort): {result.stderr[-400:]}")
        else:
            log(f"{script} regenerated in {host_dir / 'reports'}")


def mirror_run_artifacts(out: Path, host_dir: Path) -> None:
    """把运行产物镜像进版本报告目录，对齐历史 reports/v0.5.0/ 的目录形式：
    out/reports      <- host_dir/reports   （build_reports + agfs_report 的 5 个报告文件）
    out/raw_metrics  <- host_dir/metrics   （遥测/证据/校验快照）
    """
    src_reports = host_dir / "reports"
    if src_reports.is_dir():
        shutil.copytree(src_reports, out / "reports", dirs_exist_ok=True)
    src_metrics = host_dir / "metrics"
    if src_metrics.is_dir():
        shutil.copytree(src_metrics, out / "raw_metrics", dirs_exist_ok=True)


def analyze_spec(cap: str, host_dir: Path) -> dict:
    # 与 950 同口径：analyze.py 的版本标签为 container-<规格>
    version = f"container-48T{cap.upper()}"
    # 报告目录与 950 一致：runtime/reports/<规格>_<时间戳>[-后缀]/
    out = REPORTS / host_dir.name
    out.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            sys.executable,
            str(BISECT / "analyze.py"),
            "--run-root",
            str(host_dir),
            "--version",
            version,
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"analyze.py failed: {result.stderr[-2000:]}")

    commits = analyze.load_write_commits(host_dir)
    wvals = [write_group_vals(s) for s in commits]
    w: dict[str, float] = {}
    for g in W_GROUPS + ["合计"]:
        w[g] = statistics.fmean([v[g] for v in wvals]) if wvals else 0.0

    svals = []
    search_records = []
    with (host_dir / "metrics" / "search_telemetry_raw.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            rec = json.loads(line)
            search_records.append(rec)
            svals.append(analyze.search_local_metrics(rec))
    s: dict[str, float] = {}
    for g in ("查询准备", "向量召回", "结果处理"):
        s[g] = statistics.fmean([v[g] for v in svals]) if svals else 0.0
    nq = len(search_records)
    agfs = analyze._agfs_read_metrics(host_dir) or {}
    s["正文读取（AGFS）"] = (agfs.get("agfs_sum_ms", 0.0) / nq) if nq else 0.0
    s["正文读取（服务处理）"] = (agfs.get("service_sum_ms", 0.0) / nq) if nq else 0.0
    s["合计"] = sum(s[g] for g in S_GROUPS)

    # 宿主重刷运行目录 reports/（含容器侧报告），再把运行产物镜像进版本目录
    regen_reports(host_dir)
    mirror_run_artifacts(out, host_dir)

    # 交付物与 950 完全一致：本地写入检索各阶段报告 + 容器绑核性能报告
    label = f"容器 48T{cap.upper()}"
    reports = (
        ("report_local_stages.py", "本地写入检索各阶段报告.md", label),
        (
            "report_ov050_full.py",
            "OpenViking-0.5.0-容器绑核性能报告.md",
            f"{label}（node{NUMA_NODE} 绑核）",
        ),
    )
    for script, fname, lab in reports:
        rep = subprocess.run(
            [
                sys.executable,
                str(BISECT / script),
                "--run-root",
                str(host_dir),
                "--label",
                lab,
                "--out",
                str(out / fname),
            ],
            capture_output=True,
            text=True,
        )
        if rep.returncode != 0:
            raise RuntimeError(f"{script} failed: {rep.stderr[-800:]}")
        log(f"report written: {out.name}/{fname}")

    evidence = json.loads((host_dir / "container_evidence.json").read_text())
    aff = json.loads((host_dir / "metrics" / "affinity.json").read_text(encoding="utf-8"))
    evidence["real_pin_cpus"] = len(aff.get("runner_cpus", []))
    evidence["affinity_validated"] = bool(aff.get("validated"))
    rss_peak_mb = 0.0
    rss_path = host_dir / "metrics" / "memory_rss_samples.jsonl"
    if rss_path.exists():
        for line in rss_path.read_text(encoding="utf-8").splitlines():
            try:
                rss_peak_mb = max(rss_peak_mb, float(json.loads(line).get("rss_mb", 0)))
            except Exception:
                pass
    evidence["rss_peak_mb"] = round(rss_peak_mb, 1)
    (REPORTS / ".latest").write_text(out.name, encoding="utf-8")
    return {
        "cap": cap,
        "write": w,
        "search": s,
        "commits": len(commits),
        "questions": len(svals),
        "evidence": evidence,
        "report_dir": str(out),
        "run_dir": str(host_dir),
    }


def main() -> None:
    if os.environ.get("OV_REANALYZE"):
        # Log-parse-only mode (no containers): re-run analyze_spec for every
        # harvested run dir and refresh the md. Used after a
        # targeted in-run fixup (e.g. session_3 re-ingest for 48T96g).
        rows: dict[str, dict] = {}
        for cap in SPECS:
            dirs = sorted(RUNS.glob(f"48T{cap}{ROUND_TAG}_*"))
            # 多版本安全：优先选 container_evidence.json 里 ov_version 匹配的运行
            # 目录，防止不同版本的同名 48T96g_* 目录串版本（历史目录无
            # 标记时保持原行为——全部候选里取最新）。
            vdirs = []
            for d in dirs:
                ev = d / "container_evidence.json"
                if ev.exists():
                    try:
                        if json.loads(ev.read_text()).get("ov_version") == OV_VERSION:
                            vdirs.append(d)
                    except Exception:
                        pass
            if vdirs:
                dirs = vdirs
            if not dirs:
                rows[cap] = {"error": "no run dir"}
                continue
            try:
                rows[cap] = analyze_spec(cap, dirs[-1])
                w, s = rows[cap]["write"], rows[cap]["search"]
                log(
                    f"48T{cap}: write合计 {w['合计']:.3f} ms/commit ({rows[cap]['commits']} commits), "
                    f"search合计 {s['合计']:.3f} ms/题 ({rows[cap]['questions']} 题)"
                )
            except Exception as err:
                log(f"FAIL 48T{cap}: {err}")
                rows[cap] = {"error": str(err)}
        return

    RUNS.mkdir(parents=True, exist_ok=True)
    wait_memos_spec()

    stamp = time.strftime("%Y%m%d_%H%M%S")
    smoke_dir = RUNS / f"smoke{ROUND_TAG}_{stamp}"
    run_container(f"smoke{ROUND_TAG}-{stamp}", None, smoke_dir, smoke=True)
    verify_run(smoke_dir, smoke=True)
    log("smoke passed, image validated")

    rows: dict[str, dict] = {}
    for cap in SPECS:
        tag = f"48T{cap}{ROUND_TAG}_{stamp}"
        host_dir = RUNS / tag
        try:
            run_container(tag, cap, host_dir, smoke=False)
            verify_run(host_dir, smoke=False)
            rows[cap] = analyze_spec(cap, host_dir)
            w, s = rows[cap]["write"], rows[cap]["search"]
            log(f"48T{cap}: write合计 {w['合计']:.3f} ms/commit, search合计 {s['合计']:.3f} ms/题")
        except Exception as err:  # keep the other spec, report failure
            log(f"FAIL 48T{cap}: {err}")
            rows[cap] = {"error": str(err)}


if __name__ == "__main__":
    main()
