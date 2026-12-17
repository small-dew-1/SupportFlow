"""核对本机 Langfuse 的 Trace、节点以及评分数量，不调用模型。"""
import argparse
from pathlib import Path

from .publish import client, events
from .replay import read, load


def verify(run):
    metrics = {(c["case"], c["trial"]):c for c in read(run/"reports/metrics.json")["cases"]}
    expected = {}
    for case, trial, rows, result, _, folder in load(run):
        batch = list(events(run.name, rows, result, read(folder/"semantic_v2.json"), metrics[case,trial]))
        expected[rows[0]["trace_id"]] = (len(rows), sum(e["type"]=="score-create" for e in batch))
    actual = {}
    with client() as api:
        page = 1
        while True:
            reply = api.get("traces", params={"page":page,"limit":100,"tags":run.name})
            reply.raise_for_status()
            body = reply.json()
            for t in body["data"]:
                actual[t["id"]] = (len(t["observations"]), len(t["scores"]))
            if page >= body["meta"]["totalPages"]:
                break
            page += 1
    if not expected or actual != expected:
        raise RuntimeError(f"有 {len([k for k in actual.keys()|expected.keys() if actual.get(k)!=expected.get(k)])} 条不匹配，请等待异步入库后重查")
    print(len(actual), "traces,", sum(x[0] for x in actual.values()), "observations,",
          sum(x[1] for x in actual.values()), "scores")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run",type=Path,required=True)
    verify(p.parse_args().run)

