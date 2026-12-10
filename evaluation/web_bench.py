"""网页评测仅接受预设参数，每次运行单独保存，复用同一 CLI 和官方评分。"""
import asyncio
import json
import os
from pathlib import Path
import signal
import sys
import uuid
from typing import Literal

from tooling.lexical_index import RERANK_CANDIDATES

from fastapi import HTTPException
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]


class BenchInput(BaseModel):
    kind: Literal["rag", "retail", "intent"]
    split: Literal["dev", "test", "all", "train", "pilot"]
    method: Literal["bm25", "dense", "hybrid", "hybrid_rerank"] = "hybrid"
    candidate_k: int = Field(default=RERANK_CANDIDATES, ge=5, le=RERANK_CANDIDATES)


def retail_config():
    data = os.environ.get("TAU2_DATA_DIR")
    worker = os.environ.get("SUPPORTFLOW_TAU_PYTHON")
    if not data or not (Path(data)/"tau2/domains/retail/split_tasks.json").is_file() or not worker or not Path(worker).is_file():
        raise HTTPException(503, "Retail 评测需要官方题集和独立 Python 环境，请配置 TAU2_DATA_DIR 与 SUPPORTFLOW_TAU_PYTHON。")
    return Path(data).resolve(), str(Path(worker).resolve())


def validate(request):
    allowed = {"intent": {"pilot", "all"}, "retail": {"pilot", "train", "test", "all"}, "rag": {"dev", "test", "all"}}
    if request.split not in allowed[request.kind]:
        raise HTTPException(422, "题集划分与评测类型不匹配")
    if request.kind == "retail":
        retail_config()


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


async def execute(request, progress):
    base = Path(os.getenv("SUPPORTFLOW_EVAL_DIR", ROOT/"data/eval/web")).resolve()
    base.mkdir(parents=True, exist_ok=True)
    run = base / uuid.uuid4().hex
    if request.kind == "rag":
        cmd = ["evaluation.rag", "run", "--split", request.split, "--methods", request.method,
               "--candidate-k", str(request.candidate_k), "--run-id", str(run)]
    else:
        data, worker = retail_config()
        split = {"all": "base", "pilot": "train"}.get(request.split, request.split)
        cmd = ["evaluation.tau_retail", "--entry", "orchestrator", "--data", str(data), "--tau-python", worker,
               "--split", split, "--jobs", "3", "--trials", "1", "--out", str(run)]
        if request.split == "pilot":
            cmd.extend(["--only", "73"])
    log = base / (run.name + ".log")
    def update():
        if request.kind == "retail":
            manifest = run/"manifest.json"
            if manifest.is_file():
                progress(len(list(run.glob("task-*/result.json"))), len(load(manifest)["ids"]))
        elif (run/"cases.jsonl").is_file():
            def count(path):
                if not path.is_file():
                    return 0
                with path.open("rb") as stream:
                    return sum(line.endswith(b"\n") for line in stream)
            progress(count(run/"predictions.jsonl"), count(run/"cases.jsonl"))
    with log.open("wb") as output:
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", *cmd, cwd=ROOT,
            stdout=output, stderr=output, start_new_session=os.name != "nt")
        try:
            while proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), 2)
                except asyncio.TimeoutError:
                    update()
        finally:
            if proc.returncode is None:
                if os.name == "nt":
                    killer = await asyncio.create_subprocess_exec("taskkill", "/PID", str(proc.pid), "/T", "/F",
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                    await killer.wait()
                else:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                await proc.wait()
    update()
    if proc.returncode and not (request.kind == "retail" and (run/"summary.json").is_file()):
        raise RuntimeError(f"评测进程失败，请查看 {log.name}")
    if request.kind == "rag":
        report = load(run/"report.json")[request.method]
        return dict(kind="rag", run_id=run.name, metrics=report["groups"]["overall"], diagnostic=report["diagnostic_n"],
                    latency_ms=report["latency_ms_p50"])
    summary = load(run/"summary.json")
    rows = summary["results"]
    return dict(kind="retail", run_id=run.name, total=len(rows), valid=summary["valid"], passed=summary["passed"],
                pass1=summary["passed"]/len(rows), failed_ids=[r["task_id"] for r in rows if r["valid"] and not r["passed"]],
                invalid_ids=[r["task_id"] for r in rows if not r["valid"]])
