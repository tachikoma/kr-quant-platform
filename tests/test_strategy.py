import pandas as pd
import pytest

from krquant.strategy.multifactor import MultifactorStrategy


class DummyRankStrategy(MultifactorStrategy):
    def rank(self, *args, **kwargs):
        return pd.DataFrame(
            {
                "low_volatility": [-0.01, -0.03, -0.03],
                "score": [3.0, 2.0, 1.0],
            },
            index=["A", "B", "C"],
        )


def test_target_weights_redistributes_cap_deficit():
    strategy = DummyRankStrategy(cache=None, weights={}, top_n=3)

    weights = strategy.target_weights(
        ["A", "B", "C"],
        pd.Timestamp("2024-01-31"),
        pd.Timestamp("2023-01-01"),
        max_position_weight=0.40,
    )

    assert weights.sum() == pytest.approx(1.0)
    assert weights.max() <= 0.40 + 1e-10
    assert weights["A"] == pytest.approx(0.40)
    assert weights["B"] == pytest.approx(0.30)
    assert weights["C"] == pytest.approx(0.30)


def test_target_weights_leaves_cash_when_cap_is_infeasible():
    strategy = DummyRankStrategy(cache=None, weights={}, top_n=3)

    weights = strategy.target_weights(
        ["A", "B", "C"],
        pd.Timestamp("2024-01-31"),
        pd.Timestamp("2023-01-01"),
        max_position_weight=0.20,
    )

    assert weights.sum() == pytest.approx(0.60)
    assert weights.max() <= 0.20 + 1e-10
