"""只读 SKU 查询与试算。所有候选来自当前账户订单和商品目录，不产生草稿。"""
from decimal import Decimal
import re


def obj(fields, required):
    return dict(type="object", properties=fields, required=required, additionalProperties=False)


TEXT = dict(type="string", minLength=1, maxLength=100)
RULE = obj({"field": TEXT, "op": {"enum": ["=", "!=", "<", ">", "<=", ">="]},
            "value": {"type": ["string", "number"]}}, ["field", "op", "value"])
PREF = obj({"field": TEXT, "priority": dict(type="array", items=TEXT, minItems=1, maxItems=20)},
           ["field", "priority"])
TOOLS = [
    dict(name="search_product_variants",
         description="Find available replacements for an owned item_id (SKU). Use exact option keys. "
         "Hard rules in constraints, soft ordered preferences in preferences. Use current for relative comparisons. "
         "keep_other only if other options must stay unchanged. price is in dollars.",
         input_schema=obj(dict(order_id=TEXT, item_id=TEXT,
                               constraints=dict(type="array", items=RULE, maxItems=20),
                               preferences=dict(type="array", items=PREF, maxItems=10),
                               keep_other=dict(type="boolean"),
                               sort_by=TEXT, descending=dict(type="boolean")), ["order_id", "item_id"])),
    dict(name="quote_cheapest_order",
         description="Calculate the lowest order total when any variant of each product is acceptable. "
         "Keeps existing items unless cheaper. No writes. Budget in dollars.",
         input_schema=obj(dict(order_id=TEXT, budget=dict(type="number", minimum=0)), ["order_id"])),
]


def cents(amount):
    value = Decimal(str(amount)) * 100
    if not value.is_finite() or value != value.to_integral_value():
        raise ValueError("Use prices with at most two decimal places")
    return int(value)


# 数值只在同一维度比较，枚举顺序限定到具体属性。
UNITS = {"ml": ("volume", 1), "l": ("volume", 1000), "cm": ("length", 10),
         "inch": ("length", Decimal("25.4")), "inches": ("length", Decimal("25.4")),
         "ft": ("length", Decimal("304.8")), "hours": ("hours", 1), "hour": ("hours", 1),
         "mp": ("megapixels", 1), "": ("number", 1)}
# 这里比较的是当前目录中的型号档位，不能推广为跨代 CPU 性能比较。
RANKS = {"processor": ["i5", "i7", "i9"], "frame size": ["small", "medium", "large"],
         "brightness": ["low", "medium", "high"], "size": ["xs", "s", "m", "l", "xl", "xxl"],
         "resolution": ["720p", "1080p", "2k", "4k", "5k", "8k"],
         "water resistance": [f"ipx{i}" for i in range(10)]}


def normalized(field, value):
    text = str(value).strip().lower()
    if text in RANKS.get(field, []):
        return "rank", RANKS[field].index(text)
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([a-z]*)", text)
    if match and match[2] in UNITS:
        dim, factor = UNITS[match[2]]
        return dim, Decimal(match[1]) * factor
    return "text", text


def satisfies(field, actual, op, wanted):
    a, b = normalized(field, actual), normalized(field, wanted)
    if op in ("=", "!="):
        return (a == b) == (op == "=")
    if a[0] != b[0] or a[0] == "text":
        raise ValueError(f"Cannot compare {field}: check units or use exact values")
    return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]


def search(item, product, args):
    rules, prefs = args.get("constraints", []), args.get("preferences", [])
    sort = args.get("sort_by", "price")
    fields = {r["field"] for r in rules + prefs}
    original = dict(item["options"], price=item["price"])
    if not (fields | {sort}) <= original.keys():
        raise ValueError(f"Valid fields: {', '.join(original)}")
    # 原始商品不是换货候选。不得以最低价替代未满足的硬条件。
    matches = []
    for sku in product["variants"].values():
        if not sku["available"] or sku["item_id"] == item["item_id"]:
            continue
        options = dict(sku["options"], price=sku["price"])
        if args.get("keep_other") and any(options.get(k) != v for k, v in item["options"].items()
                                           if k not in fields and k != sort):
            continue
        if not all(satisfies(r["field"], options[r["field"]], r["op"],
                             original[r["field"]] if r["value"] == "current" else r["value"]) for r in rules):
            continue
        # 偏好按用户提供的顺序逐级比较，最后才比较排序目标及 SKU 编号。
        ranks = tuple(next((i for i, v in enumerate(p["priority"])
                            if satisfies(p["field"], options[p["field"]], "=", v)), len(p["priority"]))
                      for p in prefs)
        dim, val = normalized(sort, options[sort])
        if dim == "text":
            raise ValueError("Sorting needs an ordered field")
        matches.append((ranks, dim, -val if args.get("descending") else val, sku["item_id"], sku))
    if len({m[1] for m in matches}) > 1:
        raise ValueError("Incompatible units")
    candidates = [dict(sku, difference=(cents(sku["price"]) - cents(item["price"])) / 100)
                  for *_, sku in sorted(matches)[:5]]
    return dict(success=True, status="MATCH" if matches else "NO_EXACT_MATCH", matched_count=len(matches),
                candidates=candidates, product_id=item["product_id"], source_item_id=item["item_id"])


def quote(order, products, budget=None):
    # 逐行保留重复商品，原购买价始终可选。仅用于无额外规格限制的整单降价。
    total = saved = 0
    changes = []
    for item in order["items"]:
        paid = cents(item["price"])
        total += paid
        choices = [(cents(v["price"]), v["item_id"]) for v in products[item["product_id"]]["variants"].values()
                   if v["available"] and v["item_id"] != item["item_id"]]
        price, target = min(choices, default=(paid, None))
        if price < paid:
            saved += paid - price
            changes.append(dict(name=item["name"], item_id=item["item_id"], new_item_id=target, price=price / 100))
    return dict(success=True, original_total=total / 100, minimum_total=(total - saved) / 100,
                savings=saved / 100, feasible=None if budget is None else total - saved <= cents(budget),
                changes=changes)
