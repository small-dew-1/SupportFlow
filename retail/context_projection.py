"""只压缩模型可见数据。持久化、评测和写入仍使用原始工具回执。"""
import json


def model_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def project(name, result):
    if not result.get("success"):
        return result
    if name == "get_product_details":
        product = result["product"]
        variants = product.get("variants")
        if not isinstance(variants, dict) or not variants:
            return result
        # 每种规格只写一次列名。保留缺货项、价格和完整候选，不猜测用户想要的 SKU。
        if any(v.get("item_id") != k or set(v) != {"item_id", "options", "price", "available"}
               for k, v in variants.items()):
            return result
        keys = sorted({key for v in variants.values() for key in v["options"]})
        rows = [[v["item_id"], v["price"], v["available"], *(v["options"].get(k) for k in keys)]
                for v in variants.values()]
        return {**result, "product": {**product, "columns": ["item_id", "price", "available", *keys],
                                       "available_count": sum(bool(v["available"]) for v in variants.values()), "variants": rows}}
    if name == "get_user_details" and result.get("owned_orders"):
        user = dict(result["user"])
        orders = result["owned_orders"]
        # 用地址索引代替重复地址，仍支持按以前的收件地址找订单。保留商品规格和支付方式。
        addresses = []
        index = []
        for order in orders:
            address = order["address"]
            if address not in addresses:
                addresses.append(address)
            # 两个编号外形相同，订单行保留具名字段，避免模型按位置猜测。
            items = order["items"]
            index.append(dict(order_id=order["order_id"], status=order["status"],
                              address_index=addresses.index(address), items=items,
                              **{k: order[k] for k in ("tracking_ids", "original_payment_method_id") if k in order}))
        if set(user.get("orders", [])) == {o["order_id"] for o in orders}:
            user.pop("orders", None)
        return {**result, "user": user, "addresses_by_index": dict(enumerate(addresses)),
                "owned_orders": index}
    return result


def history_json(facts, limit=35000):
    # 沿用历史长度上限，按完整记录裁剪，避免从 JSON 中间截断。
    parts = []
    remaining = limit - 2
    for fact in reversed(facts):
        row = model_json({**fact, "result": project(fact["name"], fact["result"])})
        if len(row) > remaining:
            continue
        parts.append(row)
        remaining -= len(row) + 1
    return "[" + ",".join(reversed(parts)) + "]"
