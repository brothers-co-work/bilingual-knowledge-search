"""W6: every memory scenario (25, plan §6) must pass with zero metric violations."""
import pytest

from genesis import memory_eval


@pytest.mark.parametrize("case", memory_eval.SCENARIOS, ids=lambda s: s.id)
def test_memory_scenario(conn, case):
    from genesis import db
    db.truncate_all(conn)
    case.fn(memory_eval.Ctx(conn))


def test_memory_eval_has_20_plus_cases_and_zero_violations(conn):
    rep = memory_eval.run(conn)
    assert rep["n"] >= 20 and rep["passed"] == rep["n"]
    assert all(v == 0 for v in rep["violations"].values())
