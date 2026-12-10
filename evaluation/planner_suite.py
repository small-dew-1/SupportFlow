"""对与聊天相同的规划器按意图集合评分；不执行子任务。"""
import json
from pathlib import Path
from uuid import uuid4

from core.intent_recognizer import IntentCategory


async def evaluate(planner, split, progress, *, retail):
    path = Path(__file__).with_name("datasets") / "planner.jsonl"
    cases = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    if split == "pilot":
        cases = [cases[0], next(case for case in cases if len(case["intents"]) > 1)]
    rows = []
    progress(0, len(cases))
    for case in cases:
        expected = sorted(IntentCategory(label).value for label in case["intents"])
        row = dict(case, expected=expected)
        try:
            decision = await planner.plan(case["message"], retail=retail)
            predicted = sorted({task.intent.value for task in decision.plan.tasks})
            row.update(predicted=predicted, matched=expected == predicted and not decision.clarify,
                       source=decision.source, clarify=bool(decision.clarify))
        except Exception as exc:
            row.update(predicted=[], matched=False, error=type(exc).__name__)
        rows.append(row)
        progress(len(rows), len(cases))
    def group(items):
        return {"passed": sum(r["matched"] for r in items), "total": len(items)}
    return dict(kind="intent", run_id=uuid4().hex, overall=group(rows),
                simple=group([r for r in rows if len(r["expected"]) == 1]),
                compound=group([r for r in rows if len(r["expected"]) > 1]),
                errors=sum("error" in r for r in rows), cases=rows)
