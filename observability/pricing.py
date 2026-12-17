"""价格单位为人民币/百万 Token。无法确认计价口径时返回未知，禁止静默补零。"""
import math
from datetime import datetime, timedelta, timezone


def price(row, config, start_ns=None):
    rates = config.get("models", {}).get(row.get("model"), {})
    counts = [row.get("input_tokens"), row.get("output_tokens"),
              row.get("cache_read_input_tokens") or 0, row.get("cache_creation_input_tokens") or 0]
    if not all(type(n) is int and n >= 0 for n in counts):
        return None
    if rates.get("input_includes_cache"):
        counts[0] -= sum(counts[2:])
        if counts[0] < 0:
            return None
    total = 0
    for key, count in zip(("input", "output", "cache_read", "cache_write"), counts):
        if count:
            value = rates.get(key)
            if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
                return None
            total += value * count
    if config.get("schedule") == "deepseek_cn":
        # 使用请求发生时间，不能用离线重放时间。配置单价同时作为预算的高峰上界。
        if not start_ns:
            return None
        local = datetime.fromtimestamp(start_ns / 1e9, timezone(timedelta(hours=8)))
        if (local.weekday() >= 5 or local.date().isoformat() in config.get("holidays", [])
                or not (9 <= local.hour < 12 or 14 <= local.hour < 18)):
            total *= config["off_peak_factor"]
    return total / 1_000_000 if rates and config.get("currency") == "CNY" else None


def make_guard(model, config, ceiling):
    from evaluation.tau_retail.retail_budget import BudgetGuard
    rates = config["models"][model]
    values = [rates[k] for k in ("input", "cache_read", "cache_write", "output")]
    if config.get("currency") != "CNY" or not all(
            type(n) in (int, float) and math.isfinite(n) and n >= 0 for n in values + [ceiling]):
        raise ValueError("启用预算需要完整、非负的 CNY 单价和有效预算")
    # 对三个输入桶统一按最高单价预留。离线报表再按实际缓存命中拆分。
    return BudgetGuard(ceiling, max(values[:3]), values[3])

