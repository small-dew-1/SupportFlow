import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.llm_utils import create_message
from evaluation.tau_retail.retail_budget import BudgetExceeded
from evaluation.trace_eval.__main__ import evaluate, report
from evaluation.trace_eval.metrics import score
from evaluation.trace_eval.replay import ReplayMismatch, ReplayToolDispatcher, load
from observability import tracer
from observability.pricing import make_guard, price
from retail.retail_store import RetailStore
from retail.runtime import RetailRuntime

PRICES = {"currency":"CNY", "models":{"m":{"input":2, "output":4, "cache_read":1, "cache_write":2}}}


@pytest.mark.asyncio
async def test_nested_concurrent_traces(tmp_path):
    async def child(i):
        with tracer.span("agent", str(i)):
            await asyncio.sleep(0)
            with tracer.span("tool", str(i)):
                pass
    async def root():
        with tracer.trace("chat", tmp_path):
            await asyncio.gather(child(1), child(2))
    await asyncio.gather(root(), root())
    sessions = list(load(tmp_path))
    assert len(sessions) == 2
    for _, _, rows, _, _, _ in sessions:
        lookup = {r["span_id"]: r for r in rows}
        assert len(rows) == 5
        assert all(lookup[r["parent_span_id"]]["name"] == r["name"] for r in rows if r["kind"] == "tool")


@pytest.mark.asyncio
async def test_model_accounting(tmp_path):
    call = AsyncMock(return_value=SimpleNamespace(usage=dict(input_tokens=100, output_tokens=10,
                                                              cache_read_input_tokens=5)))
    client = SimpleNamespace(messages=SimpleNamespace(create=call))
    with tracer.trace("tau.trial", tmp_path, case_id="0", trial_id=1):
        for stage in ("retail", "tau.simulator", "tau.judge"):
            await create_message(client, stage=stage, model="m", messages=["secret"])
    data = evaluate(tmp_path, PRICES)
    c = data["cases"][0]
    assert c["agent_cost_cny"] == pytest.approx(.000245)
    assert c["total_cost_cny"] == pytest.approx(.000735)
    assert c["cost_coverage"] == 1
    assert evaluate(tmp_path)["summary"]["total_cost_cny"] is None
    assert "secret" not in next(tmp_path.glob("*.jsonl")).read_text()
    report(data, tmp_path / "reports")
    assert evaluate(tmp_path, PRICES) == data
    assert price({"model":"m"}, PRICES) is None
    assert price(dict(model="m", input_tokens=5, output_tokens=0, cache_read_input_tokens=2),
                 {"currency":"CNY","models":{"m":dict(PRICES["models"]["m"], input_includes_cache=True)}}) == 8e-6


@pytest.mark.asyncio
async def test_budget_prevents_dispatch(tmp_path):
    call = AsyncMock()
    token = tracer.budget.set(make_guard("m", PRICES, .000001))
    try:
        with pytest.raises(BudgetExceeded), tracer.trace("chat", tmp_path):
            await create_message(SimpleNamespace(messages=SimpleNamespace(create=call)), model="m", max_tokens=10)
        call.assert_not_called()
    finally:
        tracer.budget.reset(token)


def test_trace_retail_sqlite(tmp_path):
    store = RetailStore.open_service(tmp_path / "demo.db", language="en")
    runtime = RetailRuntime(store, None, "m")
    db = store.business_snapshot()
    order = next(v for v in db["orders"].values() if v["status"] == "delivered")
    email = db["users"][order["user_id"]]["email"]
    args = dict(order_id=order["order_id"], item_ids=[order["items"][0]["item_id"]],
                payment_method_id=order["payment_history"][0]["payment_method_id"])
    name = "return_delivered_order_items"
    with tracer.trace("chat", tmp_path):
        tracer.session("u","c")
        turn = store.begin_turn("u","c")
        runtime.dispatch("find_user_id_by_email", {"email":email}, "u","c","")
        assert not runtime.dispatch(name, {}, "u","c","")["success"]
        op = runtime.dispatch(name, args, "u","c","return")["op_id"]
        assert store.mark_pending_displayed("u","c",op,turn,True)
        with tracer.span("business","displayed", op_id=op, turn=turn):
            pass
    with tracer.trace("chat", tmp_path):
        tracer.session("u","c")
        store.begin_turn("u","c")
        result = runtime.dispatch(name,args,"u","c","Yes, please proceed.")
        assert result["action_status"] == "executed"
    rows = next(load(tmp_path))[2]
    assert email not in json.dumps(rows)
    c = score(rows, {}, {"required_tools":[name]}, store.list_events("u","c"))
    assert c["required_recall"] == 1
    assert c["counts"]["checked_commits"] == 1
    assert [k for k, _ in c["issues"]] == ["schema"]
    bad = [r for r in rows if r["name"] != "confirmation"]
    commit = next(r for r in rows if r["attrs"].get("action_status") == "executed")
    commit["attrs"]["args_hash"] = "changed"
    issues = score(bad+[commit], {})["issues"]
    assert {"duplicate_commit","confirmation","arguments_changed"} <= {k for k,_ in issues}


def test_strict_legacy_replay(tmp_path):
    pair = [{"role":"assistant","tool_calls":[{"id":"1","name":"query","arguments":{"a":1}}]},
            {"role":"tool","id":"1","content":"{}"}]
    (tmp_path/"trajectory.json").write_text(json.dumps(pair))
    replay = ReplayToolDispatcher(pair)
    with pytest.raises(ReplayMismatch):
        replay.dispatch("query", {"a":2})
    assert replay.dispatch("query", {"a":1}) == {}
    replay.finish()
    assert evaluate(tmp_path)["cases"][0]["legacy"]
    with pytest.raises(ReplayMismatch):
        replay.dispatch("query", {"a":1})


def test_export_errors_do_not_break_request(tmp_path):
    bad = tmp_path/"file"
    bad.touch()
    with tracer.trace("chat", bad):
        pass
    with pytest.raises(RuntimeError), tracer.trace("chat", bad):
        raise RuntimeError()


@pytest.mark.asyncio
async def test_replay_model_and_reference(tmp_path):
    from evaluation.trace_eval.replay import ReplayMessages
    model = ReplayMessages([{"model":"fake", "content":[{"type":"text","text":"done"}]}])
    result = await create_message(SimpleNamespace(messages=model), model="fake")
    assert result.content[0].text == "done"
    with pytest.raises(ReplayMismatch):
        await model.create(model="fake")
    pair = [{"role":"assistant","tool_calls":[{"id":"z","name":"lookup","arguments":{"id":"A"}}]},
            {"role":"tool","id":"z","content":"{}"}]
    (tmp_path/"trajectory.json").write_text(json.dumps(pair))
    refs = {tmp_path.name:{"expected_calls":[{"name":"lookup","arguments":{"id":"B"}}]}}
    assert evaluate(tmp_path, refs=refs)["cases"][0]["argument_match_rate"] == 0


@pytest.mark.asyncio
async def test_tau_budget_and_offline_replay(tmp_path, monkeypatch):
    from evaluation.tau_retail import __main__ as runner
    import hashlib
    domain = tmp_path/"tau2/domains/retail"
    domain.mkdir(parents=True)
    for name in ["tasks.json","split_tasks.json","db.json","policy.md"]:
        (domain/name).write_text('{"test":["1"]}')
    monkeypatch.setattr(runner, "PINNED_DATA", {
        name: hashlib.sha256((domain/name).read_bytes()).hexdigest() for name in runner.PINNED_DATA})
    monkeypatch.setenv("ANTHROPIC_MODEL","m")
    monkeypatch.setenv("ANTHROPIC_API_KEY","fake")
    call = AsyncMock(return_value=SimpleNamespace(usage=dict(input_tokens=10,output_tokens=5)))
    client = SimpleNamespace(messages=SimpleNamespace(create=call),close=AsyncMock())
    monkeypatch.setattr(runner,"AsyncAnthropic",lambda **k: client)
    async def run_case(args,attempt,key,n,client,model,seed,tasks):
        await create_message(client,model=model,max_tokens=50)
        return dict(valid=True,passed=True,task_id=key,trial=n)
    monkeypatch.setattr(runner,"trial",run_case)
    pricing = tmp_path/"pricing.json"
    pricing.write_text(json.dumps(PRICES))
    args = SimpleNamespace(env=tmp_path/"none", data=tmp_path, out=tmp_path/"out", entry="runtime",
                           split="test", only="", pricing=pricing, trace=True, max_cost=1, jobs=1,
                           trials=1, return_only=False)
    assert await runner.main(args) == 0
    assert evaluate(args.out)["summary"]["cost_per_success_cny"] == pytest.approx(40e-6)
    args.out = tmp_path/"blocked"
    args.max_cost = .000001
    assert await runner.main(args) == 1
    assert call.await_count == 1


@pytest.mark.parametrize("day,hour,unit", [
    ("2026-12-17",8,4.5), ("2026-12-17",9,9), ("2026-12-17",12,4.5),
    ("2026-12-17",14,9), ("2026-12-17",18,4.5), ("2026-12-19",10,4.5),
    ("2027-01-01",10,4.5),
])
def test_deepseek_price_schedule(day, hour, unit):
    from datetime import datetime
    from pathlib import Path
    cfg = json.loads((Path(__file__).resolve().parents[1]/"config/model_pricing.json").read_text())
    when = datetime.fromisoformat(f"{day}T{hour:02}:00:00+08:00")
    row = dict(model="deepseek-v4-pro", input_tokens=1_000_000,
               cache_read_input_tokens=1_000_000, output_tokens=1_000_000)
    # DeepSeek Anthropic 接口上报的普通输入不含缓存命中，不能再次相减。
    assert price(row, cfg, int(when.timestamp()*1e9)) == pytest.approx(unit * 4 + unit/30)
    assert price(row, cfg) is None
