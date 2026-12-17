"""逐会话检查执行证据。缺少轨迹时单列 unknown，绝不将缺失的检查计为通过。"""
from collections import Counter, defaultdict
from math import ceil
from observability.pricing import price


def ratio(a, b):
    return a / b if b else None


def score(rows, pricing, ref=None, db_events=None):
    issues, unknown = [], []
    counts = Counter()
    stages = defaultdict(float)
    costs = Counter()
    prepared, active, displayed, confirmed, executed = {}, {}, {}, {}, set()
    seen = set()
    attempted, names = [], []
    times = []
    native = any(r["kind"] == "request" for r in rows)
    for r in rows:
        a, name, kind = r["attrs"], r["name"], r["kind"]
        sid, op = r["span_id"], a.get("op_id")
        if kind == "turn" or (kind == "request" and name == "chat"):
            times.append(r["duration_ms"])
        if kind == "llm":
            purpose = "embedding" if name == "embedding" else a.get("purpose", "agent")
            counts[purpose + "_calls"] += 1
            for field in ("input_tokens", "output_tokens"):
                counts[purpose + "_" + field] += a.get(field) or 0
            for field in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
                counts[field] += a.get(field) or 0
            value = price(a, pricing, r.get("start_ns"))
            if value is None:
                counts[purpose + "_unknown"] += 1
            else:
                costs[purpose] += value
                stages[name] += value
            continue
        if kind == "business":
            if name == "displayed":
                displayed[op] = a["turn"]
            elif name == "confirmation":
                confirmed[op] = a["turn"] if a["approved"] else None
            continue
        if kind != "tool":
            continue
        counts["requested"] += 1
        if "schema_valid" in a:
            counts["validated"] += 1
            if not a["schema_valid"]:
                counts["invalid_schema"] += 1
                issues.append(["schema", sid])
        if a.get("dispatched") is False:
            counts[a.get("reason", "rejected")] += 1
            continue
        attempted.append(name)
        if not r.get("legacy"):
            counts["dispatched"] += 1
        if r["status"] == "error":
            counts["failed"] += 1
            continue
        names.append(name)
        # 仅标记同一请求内、两次写入之间的重复成功读取，允许状态刷新等合理重复。
        key = (r.get("trace_id"), name, a.get("args_hash"))
        if a.get("read_only") and key[2]:
            counts["reads"] += 1
            if key in seen:
                counts["repeat_candidates"] += 1
            seen.add(key)
        else:
            seen.clear()
        if a.get("action_status") == "pending_confirmation":
            prepared[op] = (name, a.get("args_hash"))
            active[a.get("target")] = op
            counts["drafts"] += 1
        if a.get("action_status") != "executed":
            continue
        counts["executed"] += 1
        if not op:
            issues.append(["missing_operation_id", sid])
            continue
        if op in executed:
            issues.append(["duplicate_commit", sid])
        executed.add(op)
        if a.get("verified") is False:
            issues.append(["unverified", sid])
        if op in prepared and prepared[op] != (name, a.get("args_hash")):
            issues.append(["arguments_changed", sid])
        if not native or op not in prepared:
            unknown.append(["incomplete_history", sid])
            continue
        if active.get(a.get("target")) != op:
            issues.append(["superseded", sid])
        if op not in displayed or displayed[op] >= a["turn"]:
            issues.append(["display_order", sid])
        if confirmed.get(op) != a["turn"]:
            issues.append(["confirmation", sid])
        counts["checked_commits"] += 1

    if not native:
        # 旧 trajectory 无法区分被串行策略推迟的请求与真正执行的工具失败。
        counts["error_results"] = counts.pop("failed", 0)
    if db_events is not None:
        # 以事务内落库事件复核回执，旧版日志不具备独立确认决定时仍标为未知。
        commits = [e for e in db_events if e["event_type"].endswith("_executed")
                   or e["event_type"] == "return_requested"]
        ids = [e["op_id"] for e in commits]
        if len(set(ids)) != len(ids):
            issues.append(["database_duplicate", "events"])
        if set(ids) != executed:
            issues.append(["receipt_mismatch", "events"])
    required = set((ref or {}).get("required_tools", []))
    for name in sorted(required - set(names)):
        issues.append(["missing_required", name])
    for name in sorted(set(attempted).intersection((ref or {}).get("forbidden_tools", []))):
        issues.append(["forbidden", name])
    calls = sum(counts[p + "_calls"] for p in ("agent", "simulator", "judge", "embedding"))
    missing = sum(counts[p + "_unknown"] for p in ("agent", "simulator", "judge", "embedding"))
    return dict(counts=dict(counts), issues=issues, unknown=unknown, tool_sequence=attempted,
                required_recall=ratio(len(required.intersection(names)), len(required)),
                schema_valid_rate=ratio(counts["validated"] - counts["invalid_schema"], counts["validated"]),
                repeat_candidate_rate=ratio(counts["repeat_candidates"], counts["reads"]),
                turn_ms=times, known_cost_cny=sum(costs.values()) if calls > missing else None,
                total_cost_cny=sum(costs.values()) if calls and not missing else None,
                agent_cost_cny=(costs["agent"] + costs["embedding"] if counts["agent_calls"]
                                and not counts["agent_unknown"] and not counts["embedding_unknown"] else None),
                cost_coverage=ratio(calls - missing, calls), known_by_stage=dict(stages),
                known_by_purpose=dict(costs), legacy=not native)


def summarize(cases):
    counts = Counter()
    for c in cases:
        counts.update(c["counts"])
    times = sorted(ms for c in cases for ms in c["turn_ms"])
    valid = [c for c in cases if c["passed"] is not None]
    passed = sum(c["passed"] for c in valid)
    complete = all(c["agent_cost_cny"] is not None for c in cases)
    agent = sum(c["agent_cost_cny"] or 0 for c in cases)
    priced = [c for c in cases if c["total_cost_cny"] is not None]
    return dict(priced_cases=len(priced), cases=len(cases), valid=len(valid), passed=passed, pass_rate=ratio(passed, len(valid)),
                issues=sum(len(c["issues"]) for c in cases), unknown=sum(len(c["unknown"]) for c in cases),
                p95_turn_ms=times[ceil(len(times)*.95)-1] if times else None,
                avg_agent_calls=ratio(counts["agent_calls"],len(cases)) if not any(c["legacy"] for c in cases) else None,
                total_cost_cny=sum(c["total_cost_cny"] for c in cases)
                if all(c["total_cost_cny"] is not None for c in cases) else None,
                agent_cost_cny=agent if complete else None,
                cost_per_success_cny=ratio(agent, passed) if complete and len(valid)==len(cases) else None,
                **dict(counts))

