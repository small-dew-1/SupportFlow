"""固定版本 τ² retail 调度器。每个任务/试验使用独立 SQLite 与官方用户和评估进程。"""
from observability import tracer
import argparse
import asyncio
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path

from anthropic import AsyncAnthropic
from dotenv import load_dotenv
from core.llm_utils import create_message, extract_text_content
from retail.retail_store import RetailStore
from retail.runtime import RetailRuntime, RetailTurnExhausted
from evaluation.tau_retail.tau_bridge import UserSimulatorBridge, to_anthropic_kwargs
from evaluation.tau_retail.tau_eval_bridge import EvalBridge

HERE = Path(__file__).resolve().parent
REVISION = "fc0055dc4e0a316c3f83133267fbd6faaa770992"
PINNED_DATA = {
    "tasks.json": "8e03ebce7901bd6218e7a7dc3105faa9324091a68058f7fe61c65262868812e8",
    "split_tasks.json": "ed0580ec52575b63fbf76568af42490da6ee7783ecb4aa81af46961291358f20",
    "policy.md": "2c9652afbce57d6e087768d37cda64d31c53d50b3e3225cfdb791bac66466467",
}
GREETING = "Hi! How can I help you today?"


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


async def trial(args, folder, task_id, trial_id, client, model, seed, tasks):
    store = RetailStore(folder / "retail.sqlite", seed, language="en")
    before = store.business_snapshot()
    if before != read(seed):
        raise RuntimeError("Initial SQLite snapshot differs from the official seed")
    runtime = RetailRuntime(store, client, model, allowed_writes={"return_delivered_order_items"} if args.return_only else None)
    if args.entry == "orchestrator":
        from agents.agent_orchestrator import AgentOrchestrator, Request
        from agents.retail_tools import retail_tools
        from agents.tools import billing_ticket_tools
        from tickets.service import TicketService
        from core.skill_loader import SkillManager
        skills = SkillManager(root_dir=str(HERE.parents[1]/"skills"))
        skills.load()
        orch = AgentOrchestrator(os.environ["ANTHROPIC_API_KEY"], os.environ.get("ANTHROPIC_BASE_URL"), model, skills)
        tickets = TicketService(folder/"tickets.sqlite", seed_orders=False)
        orch.set_shared_tools({**billing_ticket_tools(tickets), **retail_tools(tickets)})
        class RecordedReturns(RetailRuntime):
            async def handle_turn(self, *args, **kwargs):
                reply, calls = await super().handle_turn(*args, **kwargs)
                turn_calls.extend(calls)
                return reply, calls
        runtime = RecordedReturns(store, client, model)
    state, history, routes = {}, [], []
    owner, conv = "retail-customer", uuid.uuid4().hex
    async def model_callback(event, stage):
        kwargs = to_anthropic_kwargs(event["request"])
        reply = await create_message(client, stage=stage, **kwargs)
        return {"content": extract_text_content(reply.content), "usage": {
            "prompt_tokens": reply.usage.input_tokens, "completion_tokens": reply.usage.output_tokens}}

    common = dict(python_exe=args.tau_python, data_dir=args.data, tasks_path=tasks, task_id=task_id)
    user = UserSimulatorBridge(**common, worker_path=HERE/"tau_user_worker.py", llm=model,
        max_tokens=768, temperature=0, seed=300+trial_id, stderr_path=folder/"user.log",
        llm_handler=lambda e: model_callback(e, "tau.simulator"), timeout_s=180)
    messages = [{"role": "assistant", "content": GREETING}]
    termination = "max_turns"
    try:
        await user.start()
        response = GREETING
        for turn in range(40):
            event = await user.send_agent_message(response)
            text = event["content"]
            messages.append({"role": "user", "content": text})
            if event.get("is_stop"):
                termination = "user_stop"
                break
            try:
                with tracer.span("turn", "chat", turn=turn + 1):
                    if args.entry == "orchestrator":
                        turn_calls = []
                        request = Request(text, owner, conv, history=history[-5:], conversation_state=state,
                                          retail_runtime=runtime, retail_required=True)
                        outcome = await orch.run(request)
                        response, traces = outcome.response, turn_calls
                        state = request.conversation_state or {}
                        history.extend([{"role":"user","content":text},{"role":"assistant","content":response}])
                        routes.append(dict(primary=outcome.primary_agent.value, tools=outcome.tools_used, status=outcome.status))
                        save(folder/"routes.json",routes)
                    else:
                        response, traces = await runtime.handle_turn(text, owner, conv)
            except RetailTurnExhausted as exc:
                termination = "agent_exhausted"
                traces = exc.traces
            for t in traces:
                messages.append({"role": "assistant", "content": None, "tool_calls": [
                    {"name": t["name"], "arguments": t["args"], "id": t["id"], "requestor": "assistant"}]})
                messages.append({"role": "tool", "content": json.dumps(t["result"]), "id": t["id"],
                                 "requestor": "assistant", "error": not t["result"].get("success", True)})
            if termination == "agent_exhausted":
                break
            messages.append({"role": "assistant", "content": response})
            save(folder/"trajectory.json", messages)
    finally:
        await user.close()
    after = store.business_snapshot()
    save(folder/"snapshot.json", after)
    save(folder/"trajectory.json", messages)
    events = store.list_events(owner, conv)
    save(folder/"events.json", events)
    bridge = EvalBridge(**common, worker_path=HERE/"tau_eval_worker.py", snapshot_path=folder/"snapshot.json",
        trajectory_path=folder/"trajectory.json", judge_model=model, judge_max_tokens=4096,
        stderr_path=folder/"judge.log", judge_handler=lambda e: model_callback(e, "tau.judge"))
    try:
        scores = await bridge.run()
    finally:
        await bridge.close()
    save(folder/"official.json", scores)
    if scores["db"]["status"] == "DB_ERROR":
        raise RuntimeError("Official database scoring failed: " + scores["db"]["error"])
    db = scores["db"]["official_reward"]["reward"]
    nl = scores["nl"]
    nr = 1 if nl["status"] == "NOT_APPLICABLE" else nl.get("reward")
    if nr is None:
        raise RuntimeError("Official NL judgment unavailable: " + nl["status"])
    return dict(task_id=task_id, trial=trial_id, db_reward=db, nl_reward=nr, termination=termination,
                reference_diagnostic=scores["db"]["status"], nl_status=nl["status"],
                reward=db*nr, passed=termination=="user_stop" and db*nr==1, valid=True,
                changes={k:sum(v!=before[k].get(key) for key,v in table.items()) for k,table in after.items()})


async def main(args):
    load_dotenv(args.env)
    model = os.environ["ANTHROPIC_MODEL"]
    retail = args.data/"tau2/domains/retail"
    tasks, seed = retail/"tasks.json", retail/"db.json"
    for filename, expected in PINNED_DATA.items():
        if hashlib.sha256((retail/filename).read_bytes()).hexdigest() != expected:
            raise ValueError(f"Benchmark version mismatch: {filename}")
    ids = read(retail/"split_tasks.json")[args.split]
    if args.only:
        selected=args.only.split(",")
        if not set(selected)<=set(ids) or len(set(selected))!=len(selected):
            raise ValueError("Task selection outside split or repeated")
        ids=selected
    args.out.mkdir(parents=True, exist_ok=True)
    plan=dict(entry=args.entry,revision=REVISION,model=model,split=args.split,ids=ids,trials=args.trials,return_only=args.return_only)
    pricing = read(args.pricing) if args.pricing else {}
    if args.pricing:
        args.trace = True
    guard = None
    if args.max_cost is not None:
        from observability.pricing import make_guard
        guard = make_guard(model, pricing, args.max_cost)
        args.trace = True
    if args.trace:
        plan.update(trace_schema=1, pricing=pricing)
    root = HERE.parents[1]
    sources = [*sorted((root/"retail").glob("*.py")), root/"retail/tool_schemas.json",
               root/"knowledge/retail/policy.md", root/"core/llm_utils.py", *sorted(HERE.glob("*.py"))]
    sources.extend(sorted((root/"observability").glob("*.py")))
    if args.entry == "orchestrator":
        sources.extend(sorted((root/"agents").glob("*.py")))
    plan["code_sha256"] = hashlib.sha256(b"".join(
        hashlib.sha256(path.read_bytes()).digest() for path in sources)).hexdigest()
    manifest=args.out/"manifest.json"
    if manifest.exists() and read(manifest)!=plan:
        raise ValueError("Existing run has different configuration")
    save(manifest,plan)
    if args.trace:
        save(args.out/"pricing.json", pricing)
    client=AsyncAnthropic(api_key=os.environ["ANTHROPIC_API_KEY"],base_url=os.environ.get("ANTHROPIC_BASE_URL"),timeout=90,max_retries=0 if guard else 2)
    gate=asyncio.Semaphore(args.jobs)
    stopped = asyncio.Event()
    async def one(key,n):
        async with gate:
            slot=args.out/f"task-{key}-trial-{n}"
            slot.mkdir(exist_ok=True)
            result=slot/"result.json"
            if result.exists():
                previous = read(result)
                if previous["valid"] or not args.retry_invalid:
                    return previous
                # 单独保存失败尝试；显式恢复基础设施错误不会覆盖原始轨迹。
                save(slot / f"previous-{uuid.uuid4().hex}.json", previous)
            if stopped.is_set():
                return dict(task_id=key, trial=n, valid=False, passed=False, error="budget_stopped")
            attempt=slot/uuid.uuid4().hex
            attempt.mkdir()
            try:
                token = tracer.budget.set(guard)
                try:
                    with tracer.trace("tau.trial", attempt if args.trace else None,
                                      run_id=args.out.name, case_id=key, trial_id=n):
                        r=await trial(args,attempt,key,n,client,model,seed,tasks)
                finally:
                    tracer.budget.reset(token)
            except Exception as exc:
                r=dict(task_id=key,trial=n,valid=False,passed=False,error=type(exc).__name__+": "+str(exc)[:400])
            if guard and (guard.cost_stop_reason or "预算" in r.get("error", "")):
                stopped.set()
            r["attempt"] = attempt.name
            save(result,r)
            print(key,n,r.get("reward"),r.get("error",""),flush=True)
            return r
    try:
        results=await asyncio.gather(*(one(key,n) for key in ids for n in range(1,args.trials+1)))
    finally:
        await client.close()
        if guard:
            save(args.out/"budget.json", guard.summary())
    summary=dict(planned=len(results), valid=sum(r["valid"] for r in results), passed=sum(r["passed"] for r in results),results=results)
    save(args.out/"summary.json",summary)
    return int(summary["valid"]!=summary["planned"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--env",type=Path,default=Path(".env"))
    p.add_argument("--tau-python",default=sys.executable)
    p.add_argument("--split",choices=("train","test","base"),default="test")
    p.add_argument("--only",default="")
    p.add_argument("--entry",choices=("runtime","orchestrator"),default="runtime")
    p.add_argument("--return-only",action="store_true")
    p.add_argument("--retry-invalid",action="store_true")
    p.add_argument("--trials",type=int,default=1)
    p.add_argument("--jobs",type=int,default=3)
    p.add_argument("--trace",action="store_true")
    p.add_argument("--pricing",type=Path)
    p.add_argument("--max-cost",type=float)
    args=p.parse_args()
    if args.max_cost is not None and not args.pricing:
        p.error("--max-cost requires --pricing")
    if args.jobs<1 or args.trials<1:
        p.error("jobs and trials must be positive")
    sys.exit(asyncio.run(main(args)))

