import pytest
from evaluation.trace_eval.stability import aggregate


def samples():
    return [dict(case=i, trial=k, tokens=12, seconds=1, fallback=0, passed=bool(v))
            for i, outcomes in (("a", [1, 1, 1]), ("b", [0, 1, 1])) for k, v in enumerate(outcomes, 1)]


def test_average_and_consistency():
    stats, rows = aggregate(["a", "b"], 3, samples())
    assert stats["average"] == 5/6
    assert stats["pass_power"] == 0.5
    assert stats["tokens_per_suite"] == 24
    assert rows[1]["outcomes"] == "011"


@pytest.mark.parametrize("bad", [samples()[:-1], samples() + samples()[:1],
                                  [dict(samples()[0], passed=None)] + samples()[1:]])
def test_reject_incomplete(bad):
    with pytest.raises(ValueError):
        aggregate(["a", "b"], 3, bad)
