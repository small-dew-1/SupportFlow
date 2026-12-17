"""将本地 τ² 轨迹与评分批量导入本机 Langfuse v3，保留原始父子关系。"""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

import httpx
from dotenv import dotenv_values

from .replay import read, load


def stamp(ns):
    return datetime.fromtimestamp(ns/1e9, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")


def events(run, rows, result, semantic, metrics):
    # 固定 trace、观察节点、分数 ID，重复发布相同试验时不会创建重复记录。
    root = next(r for r in rows if r["kind"] == "request")
    tid, start = root["trace_id"], stamp(root["start_ns"])
    case = str(root["case_id"])
    def event(kind, body):
        key = sha256((tid+kind+body["id"]).encode()).hexdigest()[:32]
        return dict(id=key, type=kind, timestamp=start, body=body)

    yield event("trace-create", dict(id=tid, timestamp=start, name=f"retail-{case}",
        sessionId=f"{run}-{case}-{root['trial_id']}", tags=[run, "passed" if result["passed"] else "failed"],
        input=dict(case=case, trial=root["trial_id"]), output=dict(passed=result["passed"],
        termination=result["termination"], db=result["db_reward"], nl=result["nl_status"]),
        metadata=dict(run=run, case=case, **metrics["counts"])))
    for r in sorted(rows,key=lambda x:x["start_ns"]):
        a = r["attrs"]
        body = dict(id=r["span_id"],traceId=tid, name=r["name"], startTime=stamp(r["start_ns"]),
                    endTime=stamp(r["start_ns"]+round(r["duration_ms"]*1e6)),
                    level="ERROR" if r["status"]=="error" else "DEFAULT", metadata=dict(kind=r["kind"], **a))
        if r["parent_span_id"]:
            body["parentObservationId"]=r["parent_span_id"]
        if r["kind"]=="llm":
            # Langfuse token 总量必须与原始 SDK 一致，人民币成本另存自定义评分。
            usage = dict(input=a.get("input_tokens") or 0, output=a.get("output_tokens") or 0,
                         cache_read_input_tokens=a.get("cache_read_input_tokens") or 0,
                         cache_creation_input_tokens=a.get("cache_creation_input_tokens") or 0)
            body.update(model=a.get("model"), usageDetails={**usage, "total":sum(usage.values())})
            yield event("generation-create", body)
        else:
            yield event("span-create", body)
    scores = dict(official_success=int(result["passed"]), agent_cny=metrics["agent_cost_cny"],
                  benchmark_cny=metrics["total_cost_cny"], trajectory_issues=len(metrics["issues"]))
    scores.update({name: obj["value"] for name,obj in semantic["scores"].items()})
    scores["semantic_cny"] = sum(x["cost"] for x in semantic["ledger"])
    for name,value in scores.items():
        if value is not None:
            yield event("score-create", dict(id=sha256((tid+name).encode()).hexdigest()[:32],
                traceId=tid, name=name, value=value, dataType="NUMERIC",
                comment=semantic["scores"].get(name,{}).get("reason","")))


def client():
    cfg = dotenv_values(".env.langfuse")
    return httpx.Client(base_url="http://127.0.0.1:3300/api/public/", timeout=45, trust_env=False,
                        auth=(cfg["LF_PUBLIC"], cfg["LF_SECRET"]))


def main(args):
    report = read(args.run/"reports/metrics.json")
    lookup = {(c["case"],c["trial"]):c for c in report["cases"]}
    with client() as api:
        for case,trial,rows,result,_,folder in load(args.run):
            if args.only and case not in args.only.split(","):
                continue
            if not result.get("valid"):
                continue
            semantic = read(folder/"semantic_v2.json",{})
            if len(semantic.get("scores",{}))!=2:
                raise ValueError(f"缺少完整语义评分 {case}")
            batch=list(events(args.run.name,rows,result,semantic,lookup[case,trial]))
            for i in range(0,len(batch),50):
                reply=api.post("ingestion", json={"batch":batch[i:i+50]})
                reply.raise_for_status()
                if reply.json().get("errors"):
                    raise RuntimeError(str(reply.json()["errors"][:1])[:350])
            print(case,len(rows),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",type=Path,required=True)
    p.add_argument("--only")
    main(p.parse_args())


