"""按官方 train/test 划分核对全量运行，并生成可移植的 pass¹ 报告。"""
import argparse
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def score(run, splits):
    manifest = read(run / "manifest.json")
    if manifest["trials"] != 1 or manifest["split"] != "base":
        raise ValueError("需要 base 划分、每题一次的完整运行")
    partitions = read(splits)
    train, test = set(partitions["train"]), set(partitions["test"])
    if train & test or train | test != set(manifest["ids"]) or len(manifest["ids"]) != len(train) + len(test):
        raise ValueError("任务划分与运行清单不一致")

    rows = []
    for task_id in manifest["ids"]:
        slot = run / f"task-{task_id}-trial-1"
        result = read(slot / "result.json")
        if result["task_id"] != task_id or result["trial"] != 1:
            raise ValueError(f"任务编号不匹配: {task_id}")
        row = dict(task_id=task_id, split="train" if task_id in train else "test",
                   valid=result["valid"], passed=False)
        if result["valid"]:
            # 重试保留旧 attempt，使用与当前结果一致的官方评分。
            matching = False
            for artifact in slot.glob("*/official.json"):
                official = read(artifact)
                db, nl = official["db"], official["nl"]
                nl_score = 1 if nl["status"] == "NOT_APPLICABLE" else nl.get("reward")
                if (db["predicted_hash"] == db["snapshot_hash"] and
                    db.get("official_reward", {}).get("reward") == result["db_reward"] and
                    nl_score == result["nl_reward"]):
                    matching = True
                    break
            if not matching:
                raise ValueError(f"无法核对官方评分: {task_id}")
            row.update(db_reward=result["db_reward"], nl_reward=result["nl_reward"],
                       termination=result["termination"])
            row["passed"] = row["db_reward"] * row["nl_reward"] == 1 and row["termination"] == "user_stop"
            if row["passed"] != result["passed"]:
                raise ValueError(f"通过判定不一致: {task_id}")
        rows.append(row)
    metrics = {}
    for group in ("train", "test", "all"):
        subset = [row for row in rows if group == "all" or row["split"] == group]
        passed = sum(r["passed"] for r in subset)
        metrics[group] = dict(total=len(subset), valid=sum(r["valid"] for r in subset),
                              passed=passed, pass_1=passed / len(subset))
    return dict(model=manifest["model"], revision=manifest["revision"], code_sha256=manifest["code_sha256"],
                metrics=metrics, tasks=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--splits", type=Path, required=True)
    args = parser.parse_args()
    report = score(args.run, args.splits)
    path = args.run / "pass1.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf8")
    print(json.dumps(report["metrics"], indent=2))

