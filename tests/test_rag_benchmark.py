import json
import pytest

from evaluation.rag.__main__ import DATASETS, read_rows
from evaluation.rag.metrics import metrics, summarize, validate
from tooling.retail_policy import documents


def test_fixed_dataset_covers_curated_sources():
    rows = read_rows(DATASETS / "retail_v1.jsonl")
    corpus = documents()
    validate(rows, set(corpus))
    assert len(corpus) == 29
    for split, count in [("dev", 20), ("test", 40)]:
        selected = [r for r in rows if r["split"] == split]
        assert len(selected) == count
        covered = {k for r in selected for k in r["gold_qrels"]}
        assert {"faq.account_security", "faq.technical_support"} <= covered
    with pytest.raises(ValueError):
        validate(rows + rows[:1], set(corpus))
    with pytest.raises(ValueError):
        validate(rows, {"fake"})


def test_groups_alternatives_duplicates_and_missing_evidence():
    c = {"gold_qrels": {"a": 2, "b": 2, "c": 2}, "required_groups": [["a", "b"], ["c"]]}
    assert metrics(c, ["a", "a", "c"], 2)["complete"] == 1
    assert metrics(c, ["a", "unknown"], 2)["complete"] == 0
    assert metrics(c, ["unknown", "a"], 2)["mrr"] == .5


def test_diagnostic_exclusion_and_failed_query_denominator():
    cases = read_rows(DATASETS / "retail_v1.jsonl")
    sample = [cases[0], cases[1], next(c for c in cases if c["answerability"] == "no_policy")]
    rows = [{"query_id": c["query_id"], "rankings": {"bm25": list(c["gold_qrels"]) if i == 0 else []},
             "ms": {"bm25": 1}, "errors": {"bm25": "test_failure"} if i == 1 else {}}
            for i, c in enumerate(sample)]
    report = summarize(sample, rows, ["bm25"])["bm25"]
    assert report["groups"]["overall"]["complete@5"] == .5
    assert report["errors"] == report["diagnostic_n"] == 1
    with pytest.raises(ValueError):
        summarize(sample, rows[:-1], ["bm25"])

