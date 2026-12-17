"""可选 Langfuse OTLP 导出，独立 Provider 不改动应用全局追踪器。"""
import base64
import os
import json
from functools import lru_cache


@lru_cache(maxsize=1)
def provider():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    p = TracerProvider()
    # 工作台内走 Compose DNS。独立部署仍可使用原有 OTEL_* 配置。
    public = os.getenv("SUPPORTFLOW_LF_PUBLIC")
    secret = os.getenv("SUPPORTFLOW_LF_SECRET")
    if public and secret:
        token = base64.b64encode(f"{public}:{secret}".encode()).decode("ascii")
        exporter = OTLPSpanExporter(endpoint="http://web:3000/api/public/otel/v1/traces",
                                    headers={"Authorization": f"Basic {token}"})
    else:
        exporter = OTLPSpanExporter()
    p.add_span_processor(BatchSpanProcessor(exporter))
    return p


def export(rows):
    from opentelemetry.trace import set_span_in_context, Status, StatusCode
    from opentelemetry.context import Context
    tracer = provider().get_tracer("supportflow")
    nodes = {}
    for r in rows:
        parent = nodes.get(r["parent_span_id"])
        attrs = {"supportflow.trace_id": r["trace_id"], "supportflow.kind": r["kind"],
                 "session.id": r.get("session_id", r["trace_id"])}
        for k, v in r["attrs"].items():
            if v is not None:
                attrs["supportflow." + k] = v if isinstance(v, (str, int, float, bool)) else json.dumps(v)
        if r["kind"] == "llm":
            attrs["langfuse.observation.type"] = "generation"
            attrs["gen_ai.request.model"] = r["attrs"].get("model", "unknown")
        node = tracer.start_span(r["name"], context=set_span_in_context(parent) if parent else Context(),
                                 start_time=r["start_ns"], attributes=attrs)
        nodes[r["span_id"]] = node
        if r["status"] == "error":
            node.set_status(Status(StatusCode.ERROR))
        node.end(end_time=r["start_ns"] + int(r["duration_ms"] * 1e6))

