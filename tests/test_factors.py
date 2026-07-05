import numpy as np
import pandas as pd
import pytest

from krquant.factors.core import winsorize, zscore
from krquant.factors.multifactor import low_volatility, price_momentum, quality_proxy, short_term_reversal, value_score


def test_price_momentum_returns_number():
    close = pd.Series(range(1, 300), dtype=float)
    assert price_momentum(close) > 0


def test_price_momentum_too_short():
    close = pd.Series(range(1, 10), dtype=float)
    assert np.isnan(price_momentum(close))


def test_low_volatility_is_negative_std():
    close = pd.Series(range(1, 200), dtype=float)
    assert low_volatility(close) < 0


def test_short_term_reversal_positive():
    close = pd.Series(range(1, 100), dtype=float)
    val = short_term_reversal(close)
    assert val < 0


def test_short_term_reversal_negative():
    close = pd.Series(range(100, 0, -1), dtype=float)
    val = short_term_reversal(close)
    assert val > 0


def test_short_term_reversal_too_short():
    close = pd.Series(range(1, 5), dtype=float)
    assert np.isnan(short_term_reversal(close))


def test_value_score_with_div():
    fund = pd.DataFrame({"per": [10.0], "pbr": [1.2], "div": [2.5]})
    score = value_score(fund)
    expected = (1 / 10.0 + 1 / 1.2 + 2.5 / 100) / 3
    assert score == pytest.approx(expected, rel=1e-6)


def test_value_score_no_div():
    fund = pd.DataFrame({"per": [10.0], "pbr": [1.2], "div": [0.0]})
    score = value_score(fund)
    expected = (1 / 10.0 + 1 / 1.2) / 2
    assert score == pytest.approx(expected, rel=1e-6)


def test_value_score_only_one():
    fund = pd.DataFrame({"per": [0.0], "pbr": [1.2], "div": [0.0]})
    score = value_score(fund)
    assert score == pytest.approx(1 / 1.2, rel=1e-6)


def test_value_score_all_nan():
    fund = pd.DataFrame({"per": [0.0], "pbr": [0.0], "div": [0.0]})
    assert np.isnan(value_score(fund))


def test_quality_proxy():
    fund = pd.DataFrame({"eps": [500.0], "bps": [5000.0]})
    assert quality_proxy(fund) == pytest.approx(0.1, rel=1e-6)


def test_quality_proxy_negative_bps():
    fund = pd.DataFrame({"eps": [500.0], "bps": [-1000.0]})
    assert np.isnan(quality_proxy(fund))


def test_quality_proxy_empty():
    assert np.isnan(quality_proxy(pd.DataFrame()))


def test_zscore():
    s = pd.Series([1.0, 2.0, 3.0])
    result = zscore(s)
    assert abs(result.mean()) < 1e-10
    assert result.std() == pytest.approx(1.0, rel=1e-6)


def test_winsorize():
    s = pd.Series([1.0, 2.0, 3.0, 100.0])
    result = winsorize(s, 0.05, 0.95)
    assert result.max() < 100.0
