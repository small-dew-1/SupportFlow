import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from anthropic.types import TextBlock

from retail.answer_guard import cover
from retail.context_builder import RetailContextBuilder
from retail.execution_guard import check
from retail.runtime import RetailRuntime
from retail.retail_store import RetailStore
from retail.task_state import RetailTaskState


def test_missing_and_wrong_order():
    state = RetailTaskState([], 1)
    state.identify("Cancel #W12345 and #W23456")
    assert len(state.open) == 2
    state.goals[0].update(status="executed", op_id="real")
    assert check("Order #W23456 has been cancelled.", state, {"real"}, {"real"}) == "WRONG_ORDER"
    assert check("All done!", state, {"real"}, {"real"})
    assert check("Pending confirmation OP-12345678", state, set(), set())
    assert check("Order cancelled", state, set(), set()) == "RECEIPT_MISMATCH"


def test_answer_and_anchor():
    state = RetailTaskState([], 1)
    state.identify("How many options are available?")
    product = dict(product_id="P1", name="Shirt", variants={"a": {"available": True}, "b": {"available": False}})
    calls = [dict(name="get_product_details", result=dict(success=True, product=product))]
    rows = [dict(kind="visible", turn=i, role=role, content=f"{role} {i}")
            for i in range(1, 12) for role in ("user", "assistant")]
    _, packet = RetailContextBuilder(rows, [], goals=state.snapshot()).build()
    assert json.loads(packet)["prior_proposals"] == ["assistant 1"]
    assert "available variants: 1" in cover("OK", state, rows, calls, "OK")
    assert not state.open


def test_tracking_bound_to_order():
    state = RetailTaskState([], 1)
    state.identify("tracking number #W33333")
    calls = [dict(name="get_order_details", result=dict(success=True, order=dict(
        order_id=oid, fulfillments=[{"tracking_id": [num]}])))
        for oid, num in [("#W33333", "123"), ("#W44444", "456")]]
    msg = cover("OK", state, [], calls, "OK")
    assert "123" in msg and "456" not in msg


@pytest.mark.asyncio
async def test_fake_receipt_is_bounded_and_not_persisted(tmp_path):
    store = RetailStore.open_service(tmp_path / "db", language="en")
    create = AsyncMock(return_value=SimpleNamespace(content=[
        TextBlock(type="text", text="Your order has been cancelled successfully.")]))
    runtime = RetailRuntime(store, SimpleNamespace(messages=SimpleNamespace(create=create)), "test")
    before = store.business_snapshot()
    msg, calls = await runtime.handle_turn("Cancel #W5918442", "u", "c")
    assert "cannot verify" in msg and not calls and create.await_count == 3
    assert store.business_snapshot() == before
    plan, turn = store.request_plan("u", "c")
    assert turn == 1 and plan["goals"][0]["status"] == "identified"
    assert store.conversation_log("u", "c")[-1]["content"] == msg
    assert store.request_plan("u", "other")[0]["goals"] == []
    await runtime.handle_turn("Cancel #W5918442", "u", "c")
    assert create.await_count == 4
    assert store.business_snapshot() == before


@pytest.mark.parametrize("msg", [
    "I successfully verified your identity. Which address should I use?",
    "The verification is completed. Only pending orders can be changed.",
    "No orders have been cancelled. Your order will remain as it is.",
    "身份核验已完成，您希望修改哪笔订单？",
])
def test_read_only_status_needs_no_receipt(msg):
    state = RetailTaskState([], 1)
    state.identify("Update my address")
    assert not check(msg, state, set(), set())
    assert check(msg + " But I have successfully updated your address.", state, set(), set()) == "MISSING_RECEIPT"


def test_cancelled_shipment_and_other_answer():
    state = RetailTaskState([], 2)
    state.identify("Tracking number for my cancelled order?")
    orders = [dict(order_id="#W11111", status="cancelled", tracking_ids=["777"]),
              dict(order_id="#W22222", status="delivered", tracking_ids=["888"])]
    history = [dict(kind="evidence", turn=1, content=dict(name="get_user_details",
               result=dict(success=True, owned_orders=orders)))]
    msg = cover("No tracking. Your other answer.", state, history, [], "my cancelled order")
    assert "777" in msg and "888" not in msg and "No tracking" not in msg and "other answer" in msg


def test_inventory_conflict():
    state = RetailTaskState([], 1)
    state.identify("How many options are available?")
    product = dict(product_id="P", name="Hat", variants={"1": {"available": True}, "2": {"available": False}})
    calls = [dict(name="get_product_details", result=dict(success=True, product=product))]
    msg = cover("There are 2 Hat variants.", state, [], calls, "How many?")
    assert "1 available Hat variants" in msg and "2 Hat" not in msg


def test_verified_historical_receipt():
    state = RetailTaskState([], 2)
    state.add("return", "#W11111").update(status="executed", op_id="OP-abcdef")
    state.add("return", "#W22222").update(status="blocked")
    reply = "Return request submitted for #W11111. Operation ID: OP-abcdef"
    assert not check(reply, state, {"OP-abcdef"}, set())
    assert check(reply + " OP-bbbbbb", state, {"OP-abcdef"}, set()) == "UNVERIFIED_PREVIEW"


def test_both_claim_requires_two_receipts():
    state = RetailTaskState([], 1)
    state.add("cancel", "#W12345").update(status="executed", op_id="one")
    assert check("Both actions are now complete.", state, {"one"}, {"one"}) == "MISSING_RECEIPT"
    state.add("modify_address", "#W12346").update(status="executed", op_id="two")
    assert not check("Both actions are now complete.", state, {"one", "two"}, {"two"})


def test_price_list_requires_complete_search():
    state = RetailTaskState([], 1)
    state.identify("Please list them with prices")
    result = dict(success=True, order_id="#W12345", source_item_id="1234", matched_count=3,
                  candidates=[dict(item_id=str(n), available=True, options={"size": n}, price=n) for n in (12, 15)])
    calls = [dict(name="search_product_variants", result=result)]
    assert cover("OK", state, [], calls, "prices") == "OK"
    result["matched_count"] = 2
    answer = cover("The most expensive is $15.00", state, [], calls, "prices")
    assert "$12.00" in answer and "$15.00" in answer and not state.open


def test_typed_confirmation_must_bind_one_matching_displayed_draft():
    from retail.retail_store import evaluate_confirmation
    draft = dict(status="displayed", op_id="op", kind="modify_address", order_id="#W12345")
    text = "Yes, please proceed with the address change exactly as described."
    assert evaluate_confirmation(text, draft, [draft], "en").approved
    assert not evaluate_confirmation(text, draft, [draft, draft], "en").approved
    assert not evaluate_confirmation(text, draft, [dict(draft, op_id="other")], "en").approved
    for unsafe in (text.replace("address change", "cancellation"), text + " But change zip to 11111.",
                   "Do not proceed with the address change as described.", text.replace(".", "?")):
        assert not evaluate_confirmation(unsafe, draft, [draft], "en").approved
