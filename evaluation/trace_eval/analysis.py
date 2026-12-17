"""合并官方业务分、DeepEval 语义分、阶段开销与长尾样本，严格校验采集覆盖率。"""
import argparse
from collections import Counter
import csv
import json
from math import ceil
from statistics import mean, median
from .replay import load, read
from pathlib import Path


def analyze(run, splits):
    report = read(run/"reports/metrics.json")
    lookup = {(c["case"],c["trial"]):c for c in report["cases"]}
    stages, cases, delays, errors, deferred = {}, [], [], Counter(), Counter()
    judge_calls, pilot, spans = 0, 0, 0
    for case, trial, rows, result, _, folder in load(run):
        info = lookup[case,trial]
        if not result.get("valid") or info["legacy"]:
            raise ValueError(f"缺少原始轨迹或官方得分 {case}")
        sem = read(folder/"semantic_v2.json")
        if not sem or len(sem["scores"]) != 2:
            raise ValueError(f"缺少语义评审 {case}")
        scores = sem["scores"]
        judge_calls += len(sem["ledger"])
        pilot += sum(i["cost"] for i in read(folder/"semantic.json",{}).get("ledger",[]))
        ids = {s["span_id"] for s in rows}
        if len(ids)!=len(rows) or any(s["parent_span_id"] not in ids for s in rows if s["kind"]!="request"):
            raise ValueError(f"Span 父子关系异常 {case}")
        spans += len(rows)
        n = info["counts"]
        times = info["turn_ms"]
        delays.extend(times)
        for s in rows:
            a = s["attrs"]
            if s["kind"]=="tool":
                if a.get("reason")=="deferred":
                    deferred[s["name"]] += 1
                if a.get("dispatched") and s["status"]=="error":
                    errors[s["name"]] += 1
            if s["kind"]=="llm":
                stage = stages.setdefault(s["name"],Counter())
                stage["calls"] += 1
                stage["ms"] += s["duration_ms"]
                stage["miss"] += a.get("input_tokens") or 0
                stage["hit"] += a.get("cache_read_input_tokens") or 0
                stage["output"] += a.get("output_tokens") or 0
        for name, cost in info["known_by_stage"].items():
            stages[name]["cny"] += cost
        cases.append(dict(case=case,trial=trial,split=next(k for k in ("train","test") if case in splits[k]),
            passed=info["passed"],ref=info["reference_diagnostic"],db=result["db_reward"],nl=result["nl_reward"],
            coverage=scores["coverage"]["value"],grounding=scores["grounding"]["value"],
            turns=len(times),seconds=round(sum(times)/1000,3),calls=n["agent_calls"],tools=n.get("dispatched",0),
            errors=n.get("failed",0),deferred=n.get("deferred",0),agent_cny=info["agent_cost_cny"],
            known_benchmark_cny=info["known_cost_cny"],cost_coverage=info["cost_coverage"],semantic_cny=sum(x["cost"] for x in sem["ledger"]),
            trace_id=rows[0]["trace_id"]))
    if len(cases)!=len(read(run/"manifest.json")["ids"])*read(run/"manifest.json")["trials"]:
        raise ValueError("采集数量与清单不符")
    dest=run/"reports"
    with (dest/"combined.csv").open("w",encoding="utf-8-sig",newline="") as file:
        writer=csv.DictWriter(file,fieldnames=list(cases[0]))
        writer.writeheader()
        writer.writerows(sorted(cases,key=lambda c:int(c["case"])))
    summary=dict(spans=spans,turns=len(delays),p50_ms=median(delays),
        p95_ms=sorted(delays)[ceil(.95*len(delays))-1],mean_ms=mean(delays),
        stages=stages,tool_errors=errors,deferred=deferred,semantic_calls=judge_calls,pilot_cny=pilot)
    for k in ("agent_cny","known_benchmark_cny","semantic_cny"):
        summary[k]=sum(c[k] for c in cases)
    for k in ("coverage","grounding"):
        summary[k]=dict(mean=mean(c[k] for c in cases),ge80=sum(c[k]>=.8 for c in cases),
                        missed_by_official=sum(c[k]<.8 and c["passed"] for c in cases))
    for k in ("train","test","all"):
        sub=[c for c in cases if k=="all" or c["split"]==k]
        summary[k]=dict(passed=sum(c["passed"] for c in sub),size=len(sub))
    (dest/"analysis.json").write_text(json.dumps(summary,indent=2),encoding="utf8")
    return summary


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",type=Path,required=True)
    p.add_argument("--splits",type=Path,required=True)
    args=p.parse_args()
    print(json.dumps(analyze(args.run,read(args.splits)),indent=2))

