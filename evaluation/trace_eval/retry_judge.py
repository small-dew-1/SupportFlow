"""对已正常结束、仅官方 NL 评审失败的轨迹重评，保留原始失败记录。"""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from anthropic import AsyncAnthropic
from dotenv import load_dotenv
from core.llm_utils import create_message, extract_text_content
from observability import tracer
from evaluation.tau_retail.__main__ import save, read, HERE
from evaluation.tau_retail.tau_bridge import to_anthropic_kwargs
from evaluation.tau_retail.tau_eval_bridge import EvalBridge


async def retry(run, data, case):
    load_dotenv()
    summary = read(run/"summary.json")
    manifest = read(run/"manifest.json")
    model = manifest["model"]
    slot = run/f"task-{case}-trial-1"
    prev = read(slot/"result.json")
    folder = slot/prev["attempt"]
    old = read(folder/"official.json")
    if prev["valid"] or old["nl"]["status"] != "JUDGE_ERROR":
        raise ValueError("仅允许重试基础设施故障")
    messages = read(folder/"trajectory.json")
    if messages[-1]["role"]!="user" or "###STOP###" not in messages[-1]["content"]:
        raise ValueError("需要用户停止标记")
    path = next(folder.glob("*.spans.jsonl"))
    rows = list(map(json.loads,path.read_text(encoding="utf8").splitlines()))
    root = rows[0]
    temp = folder/"judge_retry"
    temp.mkdir(exist_ok=True)
    async with AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"],base_url=os.environ["ANTHROPIC_BASE_URL"],max_retries=0) as client:
        async def callback(event):
            reply=await create_message(client,stage="tau.judge",**to_anthropic_kwargs(event["request"]))
            return dict(content=extract_text_content(reply.content),usage=dict(
                prompt_tokens=reply.usage.input_tokens,completion_tokens=reply.usage.output_tokens))
        bridge=EvalBridge(python_exe=sys.executable,worker_path=HERE/"tau_eval_worker.py",data_dir=data,
            tasks_path=data/"tau2/domains/retail/tasks.json",task_id=case,snapshot_path=folder/"snapshot.json",
            trajectory_path=folder/"trajectory.json",judge_model=model,judge_max_tokens=4096,
            stderr_path=temp/"judge.log",judge_handler=callback)
        with tracer.trace("judge_recovery",temp) as attrs:
            try:
                scores=await bridge.run()
            finally:
                await bridge.close()
    nr=scores["nl"].get("reward")
    db=old["db"]["official_reward"]["reward"]
    if nr is None or scores["db"]["official_reward"]["reward"]!=db:
        raise ValueError("评审仍失败或数据库重评结果改变")
    # 重试是独立请求，保留其采集时间和原有失败节点，不改变用户等待时长。
    trace=temp/(attrs["trace_id"]+".spans.jsonl")
    original=trace.read_text(encoding="utf8")
    trace.rename(trace.with_suffix(".backup"))
    save(temp/"previous.json",prev)
    save(temp/"previous_official.json",old)
    save(temp/"previous_summary.json",summary)
    save(temp/"previous_trace.json",rows)
    for row in map(json.loads,original.splitlines()):
        if row["kind"]=="llm":
            row.update({k:root[k] for k in ("case_id","trial_id","run_id","trace_id","session_id") if k in root})
            row.update(parent_span_id=root["span_id"])
            row["attrs"]["recovery"]=True
            rows.append(row)
    final=read(folder/"snapshot.json")
    seed=read(data/"tau2/domains/retail/db.json")
    result=dict(task_id=case,trial=1,attempt=prev["attempt"],valid=True,passed=db*nr==1,reward=db*nr,
                db_reward=db,nl_reward=nr,nl_status=scores["nl"]["status"],termination="user_stop",
                reference_diagnostic=old["db"]["status"],judge_retried=True,
                changes={k:sum(v!=seed[k].get(i) for i,v in table.items()) for k,table in final.items()})
    summary["results"]=[result if x["task_id"]==case and x["trial"]==1 else x for x in summary["results"]]
    for k in ("valid","passed"):
        summary[k]=sum(x[k] for x in summary["results"])
    path.write_text("".join(json.dumps(x)+"\n" for x in rows),encoding="utf8")
    save(folder/"official.json",scores)
    save(slot/"result.json",result)
    save(run/"summary.json",summary)
    print(case,db,nr,summary["valid"],summary["passed"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",type=Path,required=True)
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--case",required=True)
    a=p.parse_args()
    asyncio.run(retry(a.run,a.data,a.case))

