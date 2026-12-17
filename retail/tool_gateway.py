"""两个零售角色共享业务授权边界，角色来自服务端，不能由工具参数指定。"""
from contextlib import closing

from jsonschema import ValidationError, validate

from retail.retail_domain import WRITE_KINDS
from retail.sku_resolver import quote, search
from retail.retail_store import safe_calculate


def failure(code, message, action):
    return dict(success=False, error=message, error_code=code, retryable=False, required_action=action)


class RetailToolGateway:
    READ_TOOLS = frozenset({
        "find_user_id_by_email", "find_user_id_by_name_zip", "get_user_details",
        "get_order_details", "get_product_details", "get_item_details",
        "list_all_product_types", "calculate", "search_product_variants", "quote_cheapest_order",
    })

    def __init__(self, store, schemas):
        self.store = store
        self.schemas = schemas
        self._index = None

    def catalog(self):
        # 服务启动后目录固定。仅索引编号关系，不缓存用户订单、库存或工具返回值。
        if self._index is None:
            with closing(self.store._connect()) as db:
                products = self.store._products(db)
            parents = {}
            for pid, product in products.items():
                for sku in product["variants"]:
                    parents.setdefault(sku, []).append(pid)
            self._index = frozenset(products), parents
        return self._index

    def catalog_read(self, name, args, owner, conv, attrs):
        products, parents = self.catalog()
        if name in ("get_product_details", "get_item_details"):
            field = "product_id" if name == "get_product_details" else "item_id"
            key = args[field].strip()
            if key in products and key in parents or len(parents.get(key, [])) > 1:
                return failure("AMBIGUOUS_ID", "Ambiguous catalog ID", "CHECK_ID")
            if key not in products and key not in parents:
                return failure("UNKNOWN_ID", "Unknown catalog ID", "CHECK_ID")
            if field == "item_id" and key in products:
                # 一个商品通常有多个 SKU，不能猜测用户选中了哪一个。
                return failure("EXPECTED_SKU", "This is a product_id. Read variants with get_product_details.",
                               "SELECT_VARIANT")
            if field == "product_id" and key in parents:
                attrs["id_correction"] = "sku_to_product"
                actual = parents[key][0]
                result = self.store.get_product_details(owner, conv, actual)
                return dict(result, resolved_args={"product_id": actual}, corrected_from="item_id")
            return getattr(self.store, name)(owner, conv, **args)
        # 先按绑定账户核验订单归属，拿真实的订单行和成交价，绝不接受模型自报的原价。
        details = self.store.get_order_details(owner, conv, args["order_id"])
        if not details["success"]:
            return failure("ORDER_NOT_FOUND", details["error"], "CHECK_ORDER_ID")
        order = details["order"]
        try:
            if name == "quote_cheapest_order":
                with closing(self.store._connect()) as db:
                    result = quote(order, self.store._products(db), args.get("budget"))
            else:
                item = next((v for v in order["items"] if v["item_id"] == args["item_id"]), None)
                if not item:
                    return failure("EXPECTED_ORDER_SKU", "Use the owned item_id from this order", "CHECK_ID")
                product = self.store.get_product_details(owner, conv, item["product_id"])
                if not product["success"]:
                    return product
                result = search(item, product["product"], args)
            return dict(result, order_id=order["order_id"], order_version=details["order_version"])
        except ValueError as exc:
            return failure("INVALID_CONSTRAINT", str(exc), "FIX_ARGUMENTS")

    @classmethod
    def permitted(cls, role, name):
        # 模型即使构造未声明的写工具，也要在派发前再次检查权限。
        return role == "returns" or (role == "order" and name in cls.READ_TOOLS)

    def execute(self, name, args, owner, conv, text, account, allow_execute, attrs, role):
        store = self.store
        if name not in self.schemas or not self.permitted(role, name):
            return failure("PERMISSION_DENIED", "Unknown tool", "STOP")
        try:
            attrs["schema_valid"] = False
            validate(args, self.schemas[name]["input_schema"])
            attrs["schema_valid"] = True
        except ValidationError as exc:
            return failure("INVALID_ARGUMENTS", exc.message, "FIX_ARGUMENTS")
        if name.startswith("find_user_id_by_"):
            # 线上 Bearer 已绑定业务账号时，核验不可切换到其他零售用户。
            if account:
                with closing(store._connect()) as db:
                    if name.endswith("email"):
                        found = db.execute("SELECT user_id FROM users WHERE email_lower=?", (args["email"].lower().strip(),)).fetchall()
                    else:
                        found = db.execute("SELECT user_id FROM users WHERE first_lower=? AND last_lower=? AND zip=?",
                            (args["first_name"].lower().strip(), args["last_name"].lower().strip(), args["zip"].strip())).fetchall()
                    if len(found) != 1 or found[0][0] != account:
                        return failure("PERMISSION_DENIED", "Identity does not match the signed-in account", "STOP")
            attrs["dispatched"] = True
            if name.endswith("email"):
                return store.find_user_by_email(owner, conv, args["email"])
            return store.find_user_by_name_zip(owner, conv, args["first_name"], args["last_name"], args["zip"])
        bound = store.bound_user_id(owner, conv)
        if bound and account and bound != account:
            return failure("PERMISSION_DENIED", "Account mismatch", "STOP")
        if not bound:
            if name != "transfer_to_human_agents":
                return failure("IDENTITY_REQUIRED", "Verify the current customer first", "VERIFY_IDENTITY")
        attrs.update(dispatched=True, verified=bool(bound))
        if name in {"get_product_details", "get_item_details", "search_product_variants", "quote_cheapest_order"}:
            return self.catalog_read(name, args, owner, conv, attrs)
        if name in WRITE_KINDS:
            # 写操作绝不自动替换编号。订单归属、数量、库存等继续由原事务再次核验。
            if "item_ids" in args:
                products, parents = self.catalog()
                for key in args["item_ids"] + args.get("new_item_ids", []):
                    if key in products or len(parents.get(key, [])) != 1:
                        return failure("EXPECTED_SKU", "Use item_id, never product_id, for each order item",
                                       "CHECK_ID")
            return store.write_action(owner, conv, name, args, text, allow_execute=allow_execute)
        if name == "get_user_details":
            if args["user_id"] != bound:
                return failure("PERMISSION_DENIED", "Only the verified user's profile can be accessed", "STOP")
            return store.get_user_details(owner, conv)
        if name == "calculate":
            return safe_calculate(args["expression"], store.language)
        if name == "transfer_to_human_agents":
            return store.record_handoff(owner, conv, args["summary"], "outside_scope")
        result = getattr(store, name)(owner, conv, **args)
        if name == "get_order_details" and not result["success"]:
            return failure("ORDER_NOT_FOUND", result["error"], "CHECK_ORDER_ID")
        return result
