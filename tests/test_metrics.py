import pandas as pd
import pytest

from krquant.backtest.metrics import benchmark_stats


def _equity_from_returns(returns: pd.Series) -> pd.Series:
    values = (1 + returns).cumprod()
    start = pd.Series([1.0], index=[returns.index[0] - pd.DateOffset(days=1)])
    return pd.concat([start, values])


def test_benchmark_stats_alpha_is_jensen_alpha_not_active_return():
    index = pd.date_range("2024-01-02", periods=6, freq="D")
    bm_ret = pd.Series([0.010, -0.004, 0.006, -0.002, 0.003, 0.005], index=index)
    beta = 0.5
    daily_alpha = 0.0001
    eq_ret = daily_alpha + beta * bm_ret

    stats = benchmark_stats(_equity_from_returns(eq_ret), _equity_from_returns(bm_ret))

    assert stats["beta"] == pytest.approx(beta)
    assert stats["alpha"] == pytest.approx(daily_alpha * 252)
    assert stats["excess_return"] != pytest.approx(stats["alpha"])
