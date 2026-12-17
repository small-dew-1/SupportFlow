"""仅处理本地文件。离线命令不导入 Agent、API 或任何在线客户端。"""
import argparse
import csv
import json
from pathlib import Path
from .metrics import score, summarize
from .replay import load, read, pairs


def evaluate(root, pricing=None, refs=None, case_id=None):
    pricing = pricing if pricing is not None else read(root / "pricing.json", {})
    cases = []
    for case, trial, rows, result, events, folder in load(root):
        if case_id is not None and case != case_id:
            continue
        ref = (refs or {}).get(case)
        out = score(rows, pricing, ref, events)
        # 原始参数只在隔离评测目录中比较，报告不输出用户参数或标准答案。
        expected = (ref or {}).get("expected_calls", [])
        if expected:
            trajectory = read(folder / "trajectory.json")
            if trajectory is None:
                out["unknown"].append(["missing_arguments", case])
            else:
                actual = [(c, r) for c, _, r in pairs(trajectory) if r.get("success", True)]
                matched = 0
                for item in expected:
                    for i, (c, r) in enumerate(actual):
                        if c["name"] != item["name"] or (item.get("action_status") and
                                item["action_status"] != r.get("action_status")):
                            continue
                        if all(k in c["arguments"] and c["arguments"][k] == v
                               for k, v in item.get("arguments", {}).items()):
                            matched += 1
                            actual.pop(i)
                            break
                    else:
                        out["issues"].append(["expected_call_mismatch", item["name"]])
                out["argument_match_rate"] = matched / len(expected)
        cases.append(dict(case=case, trial=trial, passed=result.get("passed") if result.get("valid") else None,
                          reference_diagnostic=result.get("reference_diagnostic"), **out))
    if not cases:
        raise ValueError("找不到原始 Trace 或 trajectory.json，请指定运行目录。汇总文件无法回放。")
    return dict(metric_version=1, pricing=pricing, summary=summarize(cases), cases=cases)


def report(data, folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "metrics.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8")
    with (folder / "cases.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["case", "trial", "passed", "issues", "unknown", "agent_cost_cny", "total_cost_cny"])
        for c in data["cases"]:
            writer.writerow([c["case"], c["trial"], c["passed"], len(c["issues"]),
                             len(c["unknown"]), c["agent_cost_cny"], c["total_cost_cny"]])
    lines = ["# SupportFlow 离线评测", "", "| 指标 | 结果 |", "| --- | ---: |"]
    for key, value in data["summary"].items():
        lines.append(f"| {key} | {value if value is not None else '缺少数据'} |")
    lines.extend(["", "## 待复核样本", ""])
    for c in data["cases"]:
        if c["issues"] or c["unknown"] or c["passed"] is False:
            lines.append(f'- {c["case"]} / {c["trial"]}  {c["issues"]}  {c["unknown"]}')
    (folder / "report.md").write_text("\n".join(lines), encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["score", "replay", "inspect", "compare"])
    parser.add_argument("--run-id", type=Path)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--pricing", type=Path)
    parser.add_argument("--references", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--case-id")
    parser.add_argument("--deepeval", action="store_true", help="可选的工具名对比，需提供 expected_sequence")
    parser.add_argument("--offline", action="store_true", help="默认始终离线")
    args = parser.parse_args()
    if args.offline and args.deepeval:
        parser.error("强制离线模式禁止加载外部插件")
    def run(path):
        if not path or not path.is_dir():
            parser.error("请传入存在的运行目录")
        data = evaluate(path, read(args.pricing) if args.pricing else None,
                        read(args.references) if args.references else None, args.case_id)
        if args.deepeval:
            from .deepeval_adapter import tool_correctness
            refs = read(args.references, {}) if args.references else {}
            for c in data["cases"]:
                expected = refs.get(c["case"], {}).get("expected_sequence")
                if expected:
                    c["deepeval_tool_score"] = tool_correctness(c["tool_sequence"], expected)
        return data
    for path in (args.pricing, args.references):
        if path and not path.is_file():
            parser.error(f"文件不存在 {path}")
    if args.command == "compare":
        a, b = run(args.base), run(args.candidate)
        def keys(data):
            return sorted((c["case"], c["trial"]) for c in data["cases"])
        if keys(a) != keys(b) or a["pricing"] != b["pricing"]:
            parser.error("样本、试验编号或计费口径不同，无法配对比较")
        out = {"base": a["summary"], "candidate": b["summary"]}
        out["delta"] = {k: b["summary"][k]-v for k, v in a["summary"].items()
                        if v is not None and b["summary"].get(k) is not None}
    else:
        data = run(args.run_id)
        if args.command != "inspect":
            report(data, args.out or args.run_id / "reports")
        out = data["cases"] if args.command == "inspect" else data["summary"]
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

