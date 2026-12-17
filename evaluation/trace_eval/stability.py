"""按题聚合重复运行。只读当前有效尝试，缺轮或重复轨迹时拒绝计算。"""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from .__main__ import evaluate, report
from .replay import load, read


def aggregate(ids, trials, records):
    expected = {(str(i), k) for i in ids for k in range(1, trials + 1)}
    lookup = {(r["case"], r["trial"]): r for r in records}
    if (not expected or set(lookup) != expected or len(records) != len(expected)
            or len(expected) != len(ids) * trials or any(type(r["passed"]) is not bool for r in records)):
        raise ValueError("评测缺轮、重复或存在无效结果")
    # 每题必须全部成功才计入 pass^k，不能用累计成功率的 k 次方代替。
    rows = []
    for i in ids:
        sample = [lookup[str(i), k] for k in range(1, trials + 1)]
        results = [int(r["passed"]) for r in sample]
        rows.append(dict(case=i, outcomes="".join(map(str, results)), successes=sum(results),
                         consistent=all(results), tokens=mean(r["tokens"] for r in sample),
                         seconds=mean(r["seconds"] for r in sample), fallback=sum(r["fallback"] for r in sample)))
    return dict(trials=trials, tasks=len(rows), consistent=sum(r["consistent"] for r in rows),
                pass_power=mean(r["consistent"] for r in rows),
                average=mean(r["passed"] for r in records),
                passed_by_trial=[sum(int(r["outcomes"][k]) for r in rows) for k in range(trials)],
                histogram=dict(Counter(r["successes"] for r in rows)),
                tokens_per_suite=sum(r["tokens"] for r in rows),
                seconds_per_suite=sum(r["seconds"] for r in rows)), rows


def run(root):
    manifest = read(root / "manifest.json")
    data = evaluate(root)
    scores = {(s["case"], s["trial"]): s for s in data["cases"]}
    records = []
    reasons = Counter()
    for case, trial, spans, result, _, folder in load(root):
        info = scores[case, trial]
        if (result.get("task_id"), result.get("trial")) != (case, trial):
            raise ValueError("题号或轮次不匹配")
        # 当前 Anthropic 兼容接口的 input_tokens 不含命中的缓存。
        hit = sum(s["attrs"].get("cache_read_input_tokens", 0) or 0 for s in spans
                  if s["kind"] == "llm" and s["attrs"].get("purpose", "agent") == "agent" and s["name"] != "embedding")
        counts = info["counts"]
        tokens = hit + counts["agent_input_tokens"] + counts["agent_output_tokens"]
        flags = [s["attrs"] for s in spans if s["kind"] == "guard" and s["name"] == "execution"]
        reasons.update(f["reason"] for f in flags if f["reason"] != "ok")
        history = read(folder / "trajectory.json")
        fallback = sum(m["role"] == "assistant" and str(m["content"]).startswith(
            ("I cannot verify any further changes", "Verified operations:", "Recorded this turn:")) for m in history)
        records.append(dict(case=case, trial=trial, passed=info["passed"], tokens=tokens,
                            seconds=sum(info["turn_ms"]) / 1000, fallback=fallback))
    summary, rows = aggregate(manifest["ids"], manifest["trials"], records)
    summary.update(guard_reasons=dict(reasons), fallback_messages=sum(r["fallback"] for r in rows))
    dest = root / "reports"
    report(data, dest)
    (dest / "stability.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    with (dest / "stability.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(summary)
    print(data["summary"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    run(parser.parse_args().run)
