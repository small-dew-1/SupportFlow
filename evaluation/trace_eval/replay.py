"""离线读取新旧实验。绝不加载线上工具，不从汇总分数推断缺失的执行步骤。"""
from collections import defaultdict
from pathlib import Path
import json

from observability.tracer import fingerprint


def read(path, default=None):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default


def pairs(messages):
    calls = {}
    turn = 0
    for m in messages:
        if m["role"] == "user":
            turn += 1
        for call in m.get("tool_calls") or []:
            calls[call["id"]] = call, turn
        if m["role"] == "tool":
            call, step = calls.pop(m["id"])
            result = m["content"]
            yield call, step, json.loads(result) if isinstance(result, str) else result
    if calls:
        raise ValueError("缺失工具回执")


class ReplayMismatch(ValueError):
    pass


class ReplayMessages:
    """向模拟客户端注入已录制的 SDK 回复。只消费指定顺序，不请求供应商。"""
    def __init__(self, replies):
        self.replies = iter(replies)

    async def create(self, **kwargs):
        from types import SimpleNamespace
        class Block(SimpleNamespace):
            def model_dump(self, **unused):
                return vars(self)
        record = next(self.replies, None)
        if record is None or record["model"] != kwargs["model"]:
            raise ReplayMismatch("模型或回放步数不匹配")
        return SimpleNamespace(content=[Block(**b) for b in record["content"]],
                               usage=None, stop_reason=record.get("stop_reason"))


class ReplayToolDispatcher:
    """严格匹配顺序、工具名和全部参数。偏离历史时终止，禁止回退到真实调用。"""
    def __init__(self, trajectory):
        self.calls = list(pairs(trajectory))
        self.index = 0

    def dispatch(self, name, args, *unused, **kwargs):
        if self.index >= len(self.calls):
            raise ReplayMismatch("超出原始轨迹")
        call, _, result = self.calls[self.index]
        if name != call["name"] or fingerprint(args) != fingerprint(call["arguments"]):
            raise ReplayMismatch(f"第 {self.index + 1} 个工具或参数不匹配")
        self.index += 1
        return result

    def finish(self):
        if self.index != len(self.calls):
            raise ReplayMismatch("存在未回放的工具")


def legacy(messages):
    for call, turn, result in pairs(messages):
        attrs = dict(args_hash=fingerprint(call["arguments"]), turn=turn,
                     success=result.get("success", True))
        for k in ("op_id", "action_status"):
            if k in result:
                attrs[k] = result[k]
        yield dict(kind="tool", name=call["name"], span_id=call["id"], attrs=attrs,
                   status="success" if attrs["success"] else "error", legacy=True)


def load(root):
    groups = defaultdict(list)
    folders = {}
    for path in sorted(root.rglob("*.spans.jsonl")):
        for line in path.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            if row["schema"] != 1:
                raise ValueError("不支持的 Trace 版本")
            key = row.get("session_id", row["trace_id"])
            if "case_id" in row:
                key = f'{row["case_id"]}/{row["trial_id"]}/{row["trace_id"]}'
            groups[key].append(row)
            folders[key] = path.parent
    for key, rows in groups.items():
        rows.sort(key=lambda r: r["start_ns"])
        head = rows[0]
        case, trial = head.get("case_id", key), head.get("trial_id", 1)
        slot = root / f"task-{case}-trial-{trial}" if "case_id" in head else root
        result = read(slot / "result.json", {})
        if result.get("attempt"):
            if not (slot / result["attempt"] / (head["trace_id"] + ".spans.jsonl")).exists():
                continue
        # 外层工具返回发生在内层确认检查之后，按完成时间回放。
        rows.sort(key=lambda r: r["start_ns"] + round(r["duration_ms"] * 1e6))
        yield str(case), trial, rows, result, read(folders[key] / "events.json"), folders[key]
    for path in sorted(root.rglob("trajectory.json")):
        if list(path.parent.glob("*.spans.jsonl")):
            continue
        result = read(path.parent.parent / "result.json", {})
        if result.get("attempt", path.parent.name) != path.parent.name:
            continue
        yield str(result.get("task_id", path.parent.name)), result.get("trial", 1), list(legacy(read(path))), result, read(path.parent / "events.json"), path.parent

