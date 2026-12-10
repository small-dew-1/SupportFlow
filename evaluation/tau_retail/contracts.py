"""独立验证七种写操作的 SQLite 终态。只从训练题选择输入，支付方式变更使用种子库构造。"""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from tau2.domains.retail.tools import RetailDB, RetailTools

from retail.retail_domain import WRITE_KINDS
from retail.retail_store import RetailStore


def verify(directory):
    seed_path = directory / "db.json"
    seed = json.loads(seed_path.read_text(encoding="utf8"))
    train = json.loads((directory / "split_tasks.json").read_text())["train"]
    tasks = json.loads((directory / "tasks.json").read_text(encoding="utf8"))
    candidates = {name: [] for name in WRITE_KINDS}
    for task in tasks:
        if task["id"] in train:
            for action in task["evaluation_criteria"]["actions"]:
                if action["name"] in candidates:
                    candidates[action["name"]].append(action["arguments"])

    # 训练划分没有修改支付方式的参考动作，显式覆盖这个契约。
    for order_id, order in seed["orders"].items():
        if order["status"] == "pending":
            methods = seed["users"][order["user_id"]]["payment_methods"]
            for method in methods:
                if method != order["payment_history"][0]["payment_method_id"] and methods[method]["source"] != "gift_card":
                    candidates["modify_pending_order_payment"].append(dict(order_id=order_id, payment_method_id=method))
                    break
        if candidates["modify_pending_order_payment"]:
            break

    for name, cases in candidates.items():
        for args in cases:
            reference = RetailDB.model_validate(seed)
            try:
                getattr(RetailTools(reference), name)(**args)
            except ValueError:
                continue  # 部分训练用例的操作依赖同一题先前动作。
            break
        else:
            raise AssertionError(f"No independent fixture for {name}")

        user_id = args.get("user_id") or seed["orders"][args["order_id"]]["user_id"]
        with TemporaryDirectory() as tmp:
            store = RetailStore(Path(tmp) / "contract.db", seed_path, language="en")
            owner, conv = "contract", "isolated"
            turn = store.begin_turn(owner, conv)
            store.find_user_by_email(owner, conv, seed["users"][user_id]["email"])
            prepared = store.write_action(owner, conv, name, args, "Please prepare this change.")
            assert prepared.get("action_status") == "pending_confirmation", (name, prepared)
            assert store.business_snapshot() == seed, name
            store.mark_pending_displayed(owner, conv, prepared["op_id"], turn, True)
            store.begin_turn(owner, conv)
            result = store.write_action(owner, conv, name, args, "Yes, please proceed.")
            assert result.get("action_status") == "executed", (name, result)
            assert RetailDB.model_validate(store.business_snapshot()) == reference, name
            print(f"PASS {name}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retail-data", type=Path, required=True)
    verify(parser.parse_args().retail_data)

