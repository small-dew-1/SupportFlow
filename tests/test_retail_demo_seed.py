"""小型官方格式数据仅在空库第一次打开时导入。"""

from retail.retail_store import RetailStore


def test_demo_seed_and_restart_preserves_transaction(tmp_path):
    path = tmp_path / "retail.sqlite"
    path.touch()
    store = RetailStore.open_service(path, language="en")
    snapshot = store.business_snapshot()
    assert len(snapshot["orders"]) == 4
    for uid, user in snapshot["users"].items():
        assert set(user["orders"]) == {i for i,o in snapshot["orders"].items() if o["user_id"] == uid}
    for order in snapshot["orders"].values():
        for item in order["items"]:
            assert item["item_id"] in snapshot["products"][item["product_id"]]["variants"]
    order = next(o for o in snapshot["orders"].values() if o["status"] == "delivered")
    args = dict(order_id=order["order_id"], item_ids=[order["items"][0]["item_id"]],
                payment_method_id=order["payment_history"][0]["payment_method_id"])
    owner, conv, name = "customer", "demo", "return_delivered_order_items"
    turn = store.begin_turn(owner, conv)
    store.find_user_by_email(owner, conv, snapshot["users"][order["user_id"]]["email"])
    draft = store.write_action(owner, conv, name, args, "Please return this item")
    store.mark_pending_displayed(owner, conv, draft["op_id"], turn, True)
    store = RetailStore.open_service(path, language="en")
    store.begin_turn(owner, conv)
    assert store.write_action(owner, conv, name, args, "Yes, please proceed.")["action_status"] == "executed"
    final = RetailStore.open_service(path).business_snapshot()
    assert final["orders"][order["order_id"]]["status"] == "return requested"
    assert len(final["orders"]) == 4
