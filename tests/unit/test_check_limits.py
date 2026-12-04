"""CheckLimits stays as the contract stored on check continuations."""
import pytest

from src.llm.hard_budget import CheckLimits


def test_defaults_are_within_the_contract():
    assert CheckLimits().tool_calls == 6


@pytest.mark.parametrize("kwargs", [{"tokens": True}, {"seconds": float("nan")}, {"requests": 8},
                                    {"tool_calls": 7}, {"seconds": 0}])
def test_out_of_range_limits_are_rejected(kwargs):
    with pytest.raises(ValueError):
        CheckLimits(**kwargs)
