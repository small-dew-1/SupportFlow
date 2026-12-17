"""依据真实查询结果补齐可唯一确定的数值。歧义场景只提示模型核实。"""
import re
from decimal import Decimal
from retail.task_state import QUESTIONS


def cover(response, state, history, calls, text):
    zh = bool(re.search(r"[\u4e00-\u9fff]", text))
    extra = []
    for goal in state.open:
        kind, oid = goal["kind"], goal["order_id"]
        if kind not in QUESTIONS:
            continue
        evidence = [r["content"] for r in history if r["kind"] == "evidence" and r["turn"] >= goal["turn"]]
        if kind == "prices":
            # 仅使用完整且唯一的多选项查询，防止截断列表或不同商品混在一起。
            groups = {}
            for item in evidence + calls:
                v = item["result"]
                if item["name"] != "search_product_variants" or not v.get("success"):
                    continue
                if oid and v.get("order_id") != oid:
                    continue
                groups[v.get("order_id"), v.get("source_item_id")] = v
            choices = [v for v in groups.values() if v.get("matched_count", 0) > 1]
            if len(choices) == 1:
                choice = choices[0]
                rows = choice.get("candidates", [])
                if len(rows) == choice["matched_count"] and all(s.get("available") for s in rows):
                    prices = [f"${s['price']:.2f}" for s in rows]
                    if not all(price in response for price in prices):
                        lines = [f"{s['item_id']} ({', '.join(map(str, s['options'].values()))}) {price}"
                                 for s, price in zip(rows, prices)]
                        extra.append(("匹配规格报价" if zh else "Matching options and prices") +
                                     " (" + choice["order_id"] + ")\n" + "\n".join(lines))
                    goal.update(status="answered", value=prices)
            continue
        values = {}
        # 按明确订单或唯一状态绑定物流，不能凭取消状态判定没有运单。
        if kind == "tracking":
            index = {}
            for item in [r["content"] for r in history if r["kind"] == "evidence"] + calls:
                result = item["result"]
                if result.get("success"):
                    for entry in result.get("owned_orders", []):
                        index[entry["order_id"]] = entry
            if not oid and re.search(r"cancelled|canceled|已取消", text, re.I):
                matches = [o for o in index if index[o]["status"] in ("cancelled", "canceled")]
                if len(matches) != 1:
                    continue
                oid = matches[0]
            if oid or len(index) == 1:
                for entry in index.values():
                    if not oid or oid == entry["order_id"]:
                        for num in entry.get("tracking_ids", []):
                            values[str(num)] = (entry["order_id"], str(num))
        for c in evidence + calls:
            v = c["result"]
            if not v.get("success"):
                continue
            if kind == "availability" and c["name"] == "get_product_details":
                product = v["product"]
                count = sum(bool(s["available"]) for s in product["variants"].values())
                values[product["product_id"]] = (product["name"], str(count))
            if kind == "difference" and c["name"] == "quote_cheapest_order":
                if not oid or oid == v["order_id"]:
                    values[v["order_id"]] = (v["order_id"], f"${v['savings']:.2f}")
            order = v.get("order")
            if not order or (oid and order["order_id"] != oid):
                continue
            if kind == "tracking":
                for shipment in order.get("fulfillments", []):
                    for number in shipment.get("tracking_id", []):
                        values[str(number)] = (order["order_id"], str(number))
            if kind == "total" and oid and order.get("items"):
                total = sum(Decimal(str(s["price"])) for s in order["items"])
                values[oid] = (oid, f"${total:.2f}")
        if len(values) != 1:
            continue
        name, value = next(iter(values.values()))
        if kind == "availability":
            # 仅修正明确关联当前商品的数量，避免替换价格或商品编号。
            pattern = r"(?i)\b\d+(?=\s*\**\s*" + re.escape(name) + r"\s+(?:variants|options)\b)"
            if not zh and not re.search(r"total|out of stock|unavailable|in stock", response, re.I):
                response = re.sub(pattern, value + " available", response)
        if kind == "tracking" and oid and re.search(r"no tracking|don't have tracking|没有物流|没有快递", response, re.I):
            # 只移除与唯一运单证据冲突的句子，保留同一轮的其他问题和回执。
            parts = re.split(r"(?<=[.!?。！？])\s+", response)
            response = " ".join(p for p in parts if not re.search(
                r"no tracking|don't have tracking|没有物流|没有快递", p, re.I) or
                any(i.upper().lstrip("#") != oid.lstrip("#") for i in re.findall(r"#?W\d+", p, re.I)))
        labels = {"availability": ("可用规格数", "available variants"), "tracking": ("物流单号", "tracking number"),
                  "total": ("商品合计", "item subtotal"), "difference": ("预计节省", "estimated savings")}
        label = labels[kind][0 if zh else 1]
        if not re.search(r"(?<![\d.])" + re.escape(value) + r"(?!\d)", response.replace(",", "")):
            extra.append(f"{name} — {label}: {value}")
        goal.update(status="answered", value=value)
    return "\n".join(extra + [response])
