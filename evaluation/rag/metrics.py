"""离线证据评分；失败计零，不可答题仅作诊断。"""
import math
import statistics


def validate(cases, known):
    ids = set()
    for c in cases:
        key = c["query_id"]
        relevant = {k for k, v in c["gold_qrels"].items() if v >= 2}
        groups = c["required_groups"]
        if (key in ids or not c["query"].strip() or c["split"] not in {"dev", "test"}
                or c["answerability"] not in {"answerable", "needs_order", "no_policy"}):
            raise ValueError(f"非法题目 {key}")
        ids.add(key)
        if not (set(c["gold_qrels"]) | set(c["confusable_ids"])) <= known:
            raise ValueError(f"未知条款 {key}")
        if c["answerability"] == "answerable":
            if not groups or not all(g and set(g) <= relevant for g in groups):
                raise ValueError(f"金标缺失或矛盾 {key}")
        elif groups or relevant:
            raise ValueError(f"诊断题不可携带必需证据 {key}")
    if not ids:
        raise ValueError("题集为空")


def metrics(case, ranking, k):
    top = list(dict.fromkeys(ranking))[:k]
    relevant = {x for x, grade in case["gold_qrels"].items() if grade >= 2}
    hits = relevant.intersection(top)
    first = next((i for i, key in enumerate(top, 1) if key in relevant), 0)
    return {"recall": len(hits) / len(relevant), "hit": int(bool(hits)),
            "mrr": 1 / first if first else 0,
            "complete": int(all(set(g).intersection(top) for g in case["required_groups"]))}


def summarize(cases, rows, methods):
    lookup = {r["query_id"]: r for r in rows}
    if len(lookup) != len(rows) or set(lookup) != {c["query_id"] for c in cases}:
        raise ValueError("运行未完成或预测样本重复")
    reports = {}
    for method in methods:
        scores, latencies, per_query = {}, [], {}
        for case in cases:
            row = lookup[case["query_id"]]
            ranking = row["rankings"][method]
            latencies.append(row["ms"][method])
            if case["answerability"] != "answerable":
                continue
            values = {f"{m}@{k}": v for k in (3, 5) for m, v in metrics(case, ranking, k).items()}
            if method in {"hybrid", "hybrid_rerank"}:
                values["candidate_complete@10"] = metrics(case, row["candidates"], 10)["complete"]
            per_query[case["query_id"]] = values
            for group in ("overall", case["type"]):
                scores.setdefault(group, []).append(values)
        def aggregate(items):
            return {"n": len(items), **{key: round(statistics.mean(i[key] for i in items), 6)
                                        for key in items[0]}}
        reports[method] = {"groups": {k: aggregate(v) for k, v in scores.items()},
                           "per_query": per_query, "diagnostic_n": len(rows) - len(per_query),
                           "latency_ms_p50": round(statistics.median(latencies), 2),
                           "latency_ms_p95": sorted(latencies)[math.ceil(len(rows) * .95) - 1],
                           "errors": sum(method in r["errors"] for r in rows)}
        if method == "hybrid_rerank":
            reports[method]["rerank_success"] = sum(r["reranked"] for r in rows)
            reports[method]["fallbacks"] = sum(r["rerank_status"] == "fallback" for r in rows)
    return reports

