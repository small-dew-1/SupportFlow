"""可重复的 RAG 基线、离线评分与逐题比较。运行 python -m evaluation.rag --help。"""
import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import os
import tempfile
import time
from pathlib import Path

from evaluation.rag.metrics import summarize, validate
from tooling.retail_policy import DIRECTORY, documents

from tooling.lexical_index import RERANK_CANDIDATES

METHODS = ("bm25", "dense", "hybrid", "hybrid_rerank")
DATASETS = Path(__file__).parent / "datasets"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def score(folder):
    manifest = load(folder / "manifest.json")
    cases = read_rows(folder / "cases.jsonl")
    if digest(cases) != manifest["selected_hash"]:
        raise ValueError("题集快照指纹不一致")
    report = summarize(cases, read_rows(folder / "predictions.jsonl"), manifest["methods"])
    save(folder / "report.json", report)
    return report


async def run(args, cases, corpus):
    import chromadb
    from dotenv import load_dotenv
    from tooling.knowledge_base import KnowledgeBase
    from tooling.lexical_index import fuse
    from tooling.tool_manager import MCPToolManager
    methods = args.methods.split(",")
    if not methods or len(set(methods)) != len(methods) or set(methods) - set(METHODS):
        raise ValueError("未知或重复的 method")
    selected = [c for c in cases if args.split in {"all", c["split"]}]
    if not selected:
        raise ValueError("当前 split 为空")
    manager = None
    if "hybrid_rerank" in methods:
        load_dotenv(os.getenv("RAG_ENV_FILE", ".env"), override=False)
        manager = MCPToolManager(os.environ["ANTHROPIC_API_KEY"], os.getenv("ANTHROPIC_BASE_URL") or None,
                                 os.environ["ANTHROPIC_MODEL"])
    folder = args.run_id
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "cases.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in selected), encoding="utf8")
    root = DIRECTORY.parents[1]
    files = ["tooling/knowledge_base.py", "tooling/retail_policy.py", "tooling/lexical_index.py",
             "tooling/tool_manager.py", "core/llm_utils.py", "evaluation/rag/__main__.py", "evaluation/rag/metrics.py"]
    save(folder / "manifest.json", dict(dataset=args.dataset, split=args.split, selected_hash=digest(selected),
         dataset_hash=digest(cases), corpus_hash=digest(corpus), documents=len(corpus),
         policy_commit=load(DIRECTORY / "manifest.json")["commit"],
         code_sha256={f: hashlib.sha256((root / f).read_bytes()).hexdigest() for f in files},
         methods=methods, embedding="Chroma default all-MiniLM-L6-v2", chromadb=importlib.metadata.version("chromadb"),
         rerank_model=manager._model if manager else None, cache=False, branch_k=args.candidate_k, candidate_k=args.candidate_k, final_k=5,
         concurrency=args.jobs, rrf_constant=60))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            client = chromadb.PersistentClient(path=str(Path(tmp) / "chroma"),
                settings=chromadb.Settings(anonymized_telemetry=False))
            index = KnowledgeBase.curated_index(client, Path(tmp) / "fts.sqlite3")
            gate = asyncio.Semaphore(args.jobs)
            async def one(case):
                async with gate:
                    return await query(index, manager, fuse, methods, case["query_id"], case["query"], args.candidate_k)
            with (folder / "predictions.jsonl").open("x", encoding="utf8") as stream:
                for future in asyncio.as_completed([one(c) for c in selected]):
                    record = await future
                    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                    stream.flush()
    finally:
        if manager:
            await manager._client.close()
    report = score(folder)
    print(json.dumps({m: r["groups"].get("overall") for m, r in report.items()}, ensure_ascii=False))


async def query(index, manager, fuse, methods, query_id, question, candidate_k):
    def elapsed(t):
        return round((time.perf_counter() - t) * 1000, 2)
    rankings, ms, errors = {}, {}, {}
    hybrid = any(m.startswith("hybrid") for m in methods)
    async def branch(name, fn):
        t = time.perf_counter()
        try:
            return await asyncio.to_thread(fn, question, candidate_k)
        except Exception as exc:
            errors[name] = type(exc).__name__
            return []
        finally:
            ms[name] = elapsed(t)
    names = [n for n in ("dense", "bm25") if hybrid or n in methods]
    workers = {"dense": index.search, "bm25": index._lexical.search}
    start = time.perf_counter()
    raw = dict(zip(names, await asyncio.gather(*(branch(n, workers[n]) for n in names))))
    for name, hits in raw.items():
        rankings[name] = [h["clause_id"] for h in hits]
    candidates = []
    reranked, status = False, "disabled"
    if hybrid:
        hits = fuse([raw["dense"], raw["bm25"]], candidate_k)
        candidates = [h["clause_id"] for h in hits]
        rankings["hybrid"] = candidates[:5]
        ms["hybrid"] = elapsed(start)
        if all(name in errors for name in names):
            errors["hybrid"] = "all_branches_failed"
        if manager:
            t = time.perf_counter()
            ordered, reranked = await manager._rerank_with_status(question, hits, 5, knowledge=True)
            ms["rerank_only"] = elapsed(t)
            ms["hybrid_rerank"] = elapsed(start)
            rankings["hybrid_rerank"] = [h["clause_id"] for h in ordered]
            status = "success" if reranked else ("fallback" if len(hits) > 1 else "insufficient_candidates")
            if "hybrid" in errors:
                errors["hybrid_rerank"] = errors["hybrid"]
    return dict(query_id=query_id, rankings=rankings, ms=ms, errors=errors, candidates=candidates,
                reranked=reranked, rerank_status=status)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("validate", "run"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--dataset", default="retail_v1", help="内置题集名或自定义 JSONL 路径")
        if name == "run":
            cmd.add_argument("--split", choices=["dev", "test", "all"], default="all")
            cmd.add_argument("--methods", default=",".join(METHODS))
            cmd.add_argument("--candidate-k", type=int, default=RERANK_CANDIDATES,
                             choices=range(5, RERANK_CANDIDATES + 1), metavar=f"5..{RERANK_CANDIDATES}",
                             help="双路召回及 RRF 候选上限，最终固定取前 5")
            cmd.add_argument("--jobs", type=int, choices=range(1, 9), default=1)
            cmd.add_argument("--run-id", type=Path, required=True)
    sub.add_parser("score").add_argument("--run-id", type=Path, required=True)
    comp = sub.add_parser("compare")
    comp.add_argument("--base", type=Path, required=True)
    comp.add_argument("--candidate", type=Path, required=True)
    args = parser.parse_args()
    if args.cmd == "score":
        score(args.run_id)
    elif args.cmd == "compare":
        left, right = (load(p / "manifest.json") for p in (args.base, args.candidate))
        if left["selected_hash"] != right["selected_hash"]:
            raise ValueError("题集不同，无法逐题比较")
        a, b = score(args.base), score(args.candidate)
        result = {}
        for method in sorted(a.keys() & b.keys()):
            x, y = a[method]["per_query"], b[method]["per_query"]
            result[method] = {tag: sorted(q for q in x if (y[q]["complete@5"] - x[q]["complete@5"]) == direction)
                              for tag, direction in (("improved", 1), ("regressed", -1))}
            result[method]["delta"] = {k: round(v - a[method]["groups"]["overall"][k], 6)
                                      for k, v in b[method]["groups"]["overall"].items() if k != "n"}
        print(json.dumps({"corpus_changed": left["corpus_hash"] != right["corpus_hash"], "methods": result}))
    else:
        path = Path(args.dataset) if args.dataset.endswith(".jsonl") else DATASETS / (args.dataset + ".jsonl")
        cases = read_rows(path)
        corpus = documents()
        validate(cases, set(corpus))
        if args.cmd == "run":
            asyncio.run(run(args, cases, corpus))
        else:
            print(f"{len(cases)} questions, {len(corpus)} documents")


if __name__ == "__main__":
    main()

