"""上下文只改变模型视图，不改变调用、回执或用户原文。"""
import json
from copy import deepcopy

from retail.context_builder import RetailContextBuilder


def fact(name, result, **args):
    return {"kind": "evidence", "content": {"name": name, "args": args, "result": result}}


def order(oid, version):
    return fact("get_order_details", {"success": True, "order_version": version,
                "order": {"order_id": oid, "status": "pending"}}, order_id=oid)


def test_latest_order_and_receipts_survive_budget():
    history = [order("A", 1), order("B", 1), order("A", 2)]
    for op in ("one", "two"):
        history.append(fact("modify_pending_order_address", dict(success=True,
                            action_status="executed", op_id=op), order_id="B"))
    original = deepcopy(history)
    pending = [dict(op_id="three", kind="cancel", args={"order_id": "A"}, status="displayed")]
    _, text = RetailContextBuilder(history, pending, budget=1).build()
    state = json.loads(text)
    results = [e["result"] for e in state["observations"]]
    assert [r.get("order_version") for r in results[:2]] == [1, 2]
    assert [r["op_id"] for r in results[2:]] == ["one", "two"]
    assert state["active_drafts"]["three"]["args"]["order_id"] == "A"
    assert history == original


def test_repeat_requires_visible_identical_evidence_and_no_write():
    b = RetailContextBuilder([order("A", 1)], [])
    b.build()
    def view(version):
        f = order("A", version)["content"]
        return json.loads(b.tool_text(f["name"], f["args"], f["result"]))
    assert "unchanged" in view(1)
    assert view(2)["order_version"] == 2
    b.tool_text("change", {}, {"action_status": "executed"})
    assert view(2)["order_version"] == 2


def test_long_history_preserves_constraints_and_latest_answer():
    rows = [{"kind": "visible", "role": role, "content": f"{role}-{i}!"}
            for i in range(25) for role in ("user", "assistant")]
    msgs, _ = RetailContextBuilder(rows, []).build()
    assert len(msgs) == 18
    assert all(f"user-{i}!" in json.dumps(msgs) for i in range(25))
    assert msgs[-1]["content"] == "assistant-24!"


def test_no_reference_to_evicted_evidence():
    f = fact("get_item_details", {"success": True, "item": "original"}, item_id="a")
    b = RetailContextBuilder([f], [], budget=1)
    b.build()
    assert "original" in b.tool_text("get_item_details", {"item_id": "a"}, f["content"]["result"])

