"""只记录结构化元数据。原始请求、提示词、工具结果及异常正文不进入 Trace。"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

log = logging.getLogger(__name__)
_current = ContextVar("sf_trace", default=None)
_parent = ContextVar("sf_parent", default=None)
budget = ContextVar("sf_budget", default=None)
_secret = secrets.token_bytes(32)


def enabled(key):
    return os.getenv(key, "").lower() in ("true", "1", "yes")


def fingerprint(data):
    # 避免对短订单号、邮箱等低熵字段直接做可枚举的哈希。
    key = os.getenv("TRACE_HASH_KEY", "").encode() or _secret
    raw = json.dumps(data, sort_keys=True, default=str).encode()
    return hmac.new(key, raw, hashlib.sha256).hexdigest()


def annotate(**attrs):
    node = _parent.get()
    if node:
        node["attrs"].update(attrs)


def session(owner, conv):
    state = _current.get()
    if state:
        state["meta"]["session_id"] = fingerprint([owner, conv])


@contextmanager
def span(kind, name, **attrs):
    state = _current.get()
    if not state or state.get("closed"):
        yield {}
        return
    parent = _parent.get()
    row = dict(span_id=secrets.token_hex(8), parent_span_id=parent and parent["span_id"],
               kind=kind, name=name, start_ns=time.time_ns(), status="success", attrs=attrs)
    # 各 asyncio Task 共享请求内的记录列表，当前父节点则按 Task 隔离。
    state["rows"].append(row)
    token = _parent.set(row)
    start = time.monotonic_ns()
    try:
        yield attrs
    except BaseException as exc:
        row.update(status="error", error=type(exc).__name__)
        raise
    finally:
        row["duration_ms"] = (time.monotonic_ns() - start) / 1e6
        if attrs.get("success") is False:
            row["status"] = "error"
        _parent.reset(token)


@contextmanager
def trace(name, folder=None, **meta):
    if folder is None and not enabled("TRACE_ENABLED"):
        yield {}
        return
    state = dict(meta=dict(schema=1, trace_id=secrets.token_hex(16), **meta), rows=[])
    token, parent = _current.set(state), _parent.set(None)
    try:
        with span("request", name, trace_id=state["meta"]["trace_id"]) as attrs:
            yield attrs
    finally:
        _parent.reset(parent)
        _current.reset(token)
        state["closed"] = True
        rows = [dict(**state["meta"], **r) for r in state["rows"] if "duration_ms" in r]
        try:
            if folder is not None or os.getenv("TRACE_LOCAL_ENABLED", "true").lower() == "true":
                # 每个请求独立文件，避免多 worker 追加同一文件导致行交错。
                path = Path(folder or os.getenv("TRACE_LOCAL_DIR", "data/eval/traces"))
                path.mkdir(parents=True, exist_ok=True)
                target = path / (state["meta"]["trace_id"] + ".spans.jsonl")
                tmp = target.with_suffix(".tmp")
                tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf8")
                tmp.replace(target)
            if enabled("TRACE_LANGFUSE_ENABLED"):
                from .otel import export
                export(rows)
        except Exception as exc:
            log.warning("Trace 导出失败 %s", type(exc).__name__)


def observed(kind, name):
    def decorate(fn):
        @wraps(fn)
        async def wrapper(*args, **kwargs):
            with span(kind, name):
                if kind == "mcp":
                    annotate(tool=args[1] if len(args) > 1 else kwargs.get("name"))
                result = await fn(*args, **kwargs)
                if kind == "mcp":
                    annotate(success=getattr(result, "success", None))
                return result
        return wrapper
    return decorate


def tool_result(attrs, result):
    if isinstance(result, dict):
        for key in ("success", "action_status", "op_id"):
            if key in result:
                attrs[key] = result[key]

