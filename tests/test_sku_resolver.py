"""目录编号、硬条件、偏好和整单预算的离线回归。"""
import json
import os
from pathlib import Path

import pytest

from retail.retail_store import RetailStore
from retail.runtime import RetailRuntime
from retail.sku_resolver import quote, satisfies, search


@pytest.fixture
def call(tmp_path):
    store = RetailStore.open_service(tmp_path / "sku.db", language="en")
    runtime = RetailRuntime(store, None, "test")
    before = store.business_snapshot()
    assert runtime.dispatch("find_user_id_by_email", {"email": "sofia.rossi2645@example.com"},
                            "user", "conv", "")["success"]
    yield lambda name, **kwargs: runtime.dispatch(name, kwargs, "user", "conv", "")
    assert store.business_snapshot() == before
    assert not store.active_pending("user", "conv")


def test_id_correction_read_only(call):
    sku, product = "6117189161", "3377618313"
    corrected = call("get_product_details", product_id=sku)
    assert corrected["resolved_args"] == {"product_id": product}
    assert corrected["product"]["product_id"] == product
    assert call("get_item_details", item_id=product)["error_code"] == "EXPECTED_SKU"
    assert call("get_item_details", item_id="999")["error_code"] == "UNKNOWN_ID"
    assert call("modify_pending_order_items", order_id="#W5918442", item_ids=[sku],
                new_item_ids=[product], payment_method_id="credit_card_5051208")["error_code"] == "EXPECTED_SKU"


def test_order_scope_and_constraints(call):
    args = dict(order_id="#W5918442", item_id="6117189161")
    rule = dict(field="color", op="=", value="black")
    result = call("search_product_variants", **args, constraints=[rule], keep_other=True)
    assert result["matched_count"] == 1
    assert result["candidates"][0]["item_id"] == "6700049080"
    assert result["candidates"][0]["difference"] == -14.75
    assert call("search_product_variants", **args, constraints=[dict(rule, value="pink")])["status"] == "NO_EXACT_MATCH"
    assert call("search_product_variants", **args, constraints=[dict(rule, field="bogus")])["error_code"] == "INVALID_CONSTRAINT"
    assert call("quote_cheapest_order", order_id="#W4817420")["error_code"] == "ORDER_NOT_FOUND"
    assert call("quote_cheapest_order", order_id="#W5918442", budget=10)["feasible"] is False


@pytest.mark.parametrize("field,x,op,y", [
    ("size", "XL", ">", "M"), ("capacity", "1L", "=", "1000ml"),
    ("brightness", "low", "<", "medium"), ("resolution", "4K", ">", "1080p"),
    ("frame size", "large", ">", "medium"), ("processor", "i9", ">=", "i7"),
    ("resolution", "20MP", "<", "24MP"),
    ("length", "1 inch", "=", "2.54 cm"),
])
def test_units(field, x, op, y):
    assert satisfies(field, x, op, y)
    with pytest.raises(ValueError):
        satisfies("capacity", "1L", ">", "1 inch")


def test_priority_and_availability():
    def variant(i, price, color, available=True):
        return dict(item_id=i, price=price, available=available, options={"color": color})
    options = [variant("A", 50, "black"), variant("B", 40, "red"),
               variant("C", 10, "blue"), variant("D", 1, "red", False)]
    product = {"variants": {s["item_id"]: s for s in options}}
    source = dict(options[0], product_id="P", name="Test product")
    result = search(source, product, dict(preferences=[dict(field="color", priority=["red", "blue"])]))
    assert [v["item_id"] for v in result["candidates"]] == ["B", "C"]
    total = quote({"items": [source, source]}, {"P": product}, 20)
    assert total["minimum_total"] == 20 and total["feasible"] and len(total["changes"]) == 2


def test_budget_retains_cheaper_owned_item():
    path = os.getenv("TAU_RETAIL_TEST_SEED")
    if not path:
        pytest.skip("requires retail seed")
    seed = json.loads(Path(path).read_text(encoding="utf8"))
    order = seed["orders"]["#W9348897"]
    result = quote(order, seed["products"], 1131)
    assert result["original_total"] == 1166.98
    assert result["minimum_total"] == 1130.85
    assert result["savings"] == 36.13 and result["feasible"]
    assert len(result["changes"]) == 3
    assert not quote(order, seed["products"], 950)["feasible"]

