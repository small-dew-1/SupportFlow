"""零售上下文只在请求内构建，不改变工具执行、原始会话或授权依据。"""
import json
from retail.context_projection import model_json, project


def _key(name, args):
    return name, json.dumps(args, sort_keys=True, ensure_ascii=False)


class RetailContextBuilder:
    def __init__(self, history, pending, budget=None, goals=()):
        self.history = history
        self.pending = pending
        # 工具证据按字符设置软预算，避免依赖与实际模型不一致的分词器。
        self.goals = goals
        self.budget = budget if budget is not None else min(32000, max(14000, 10000 + 4500 * len(goals)))
        self.reads = {}

    def build(self):
        messages = [{"role": r["role"], "content": r["content"]}
                    for r in self.history if r["kind"] == "visible"]
        # 普通会话完整保留。长会话保留最近 8 轮和较早的用户原文，减少重复客服回复。
        if len(messages) > 16:
            earlier = [m["content"] for m in messages[:-16] if m["role"] == "user"]
            messages = [{"role": "user", "content": "Earlier customer messages in order: " + model_json(earlier)},
                        {"role": "assistant", "content": "Understood."}] + messages[-16:]
        # 较早的未结任务保留当时的客服方案，防止“上次第二种”失去指代。
        anchors = {g["turn"] for g in self.goals}
        plans = [r["content"] for r in self.history if r["kind"] == "visible" and r["role"] == "assistant"
                 and r.get("turn") in anchors and not any(m["content"] == r["content"] for m in messages)]
        visible = {m["content"] for m in messages if m["role"] == "assistant"}
        # 草稿以数据库当前状态为准。用户约束、否定、曾经展示的方案保留原话。
        active = {p["op_id"]: {k: p[k] for k in ("kind", "status", "args")} for p in self.pending}
        evidence, seen, orders = [], set(), {}
        for row in reversed(self.history):
            if row["kind"] != "evidence":
                continue
            fact = row["content"]
            name, args, raw = fact["name"], fact["args"], fact["result"]
            status = raw.get("action_status")
            if status == "pending_confirmation":
                # 已撤销或已执行的预览不能作为本轮待确认任务。
                if raw.get("op_id") in active and raw.get("display_text") not in visible:
                    active[raw["op_id"]]["preview"] = raw.get("preview")
                continue
            key = _key(name, args)
            ok = raw.get("success")
            pinned = status == "executed" or name.startswith("find_user_id_by_") and ok
            if not ok:
                # 仅保留最近错误，避免将已纠正的失败当作当前状态。
                if key in seen or len(evidence) >= 4:
                    continue
                key = ("error", key)
            elif status != "executed":
                if key in seen:
                    continue
            seen.add(key)
            result = project(name, raw)
            if ok and "order" in raw and isinstance(raw["order"], dict):
                order = raw["order"]
                oid = order.get("order_id")
                if oid and oid in orders:
                    # 旧快照只保留操作回执和参数，历史订单不能覆盖新状态。
                    if status != "executed":
                        continue
                    result = {k: v for k, v in raw.items() if k != "order"}
                elif oid:
                    orders[oid] = order
                    pinned = True
            if ok and name == "get_user_details":
                pinned = True
                # 同一订单详情已经在后续读取或回执中出现，索引只留引用。
                for item in result.get("owned_orders", []):
                    detail = orders.get(item["order_id"])
                    if detail and "status" in detail:
                        item["status"] = detail["status"]
                        item.pop("items", None)
                        item.pop("address_index", None)
            entry = {"name": name, "result": result}
            if status == "executed" or not ok or name in {"search_product_variants", "quote_cheapest_order"}:
                entry["args"] = args
            elif name.startswith("get_") and not any(k in raw for k in ("order", "product", "user")):
                entry["args"] = args
            if any(g["turn"] == row.get("turn") for g in self.goals):
                pinned = True
            evidence.append((entry, pinned, key, raw))
        self.reads.clear()
        # 保护核验结果、待办、真实回执和最新订单。只淘汰可重新查询的整条记录。
        left = self.budget - len(model_json(active))
        kept = set()
        for index, (entry, pinned, key, raw) in sorted(enumerate(evidence), key=lambda x: not x[1][1]):
            size = len(model_json(entry)) + 1
            if pinned or size <= left:
                kept.add(index)
                left -= size
                if entry["name"].startswith("get_") and raw.get("success") and entry["name"] != "get_user_details":
                    self.reads[key] = raw
        facts = [evidence[i][0] for i in sorted(kept, reverse=True)]
        state = {"active_drafts": active, "observations": facts}
        if self.goals:
            state["open_hints"] = self.goals
            state["prior_proposals"] = plans
        return messages, model_json(state)

    def tool_text(self, name, args, result):
        # 工具已真实执行。仅当提示词中有完全相同的成功读取时，才返回引用。
        if name.startswith("get_") and result.get("success"):
            key = _key(name, args)
            if self.reads.get(key) == result:
                return model_json({"success": True, "unchanged": "See previous identical read for these arguments."})
            self.reads[key] = result
        elif result.get("action_status") == "executed":
            self.reads.clear()
        return model_json(project(name, result))

