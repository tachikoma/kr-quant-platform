import pandas as pd

from krquant.backtest.engine import BacktestEngine


class RecordingStrategy:
    def __init__(self):
        self.calls = []

    def target_weights(self, *args, **kwargs):
        self.calls.append(kwargs)
        return pd.Series({"AAA": kwargs["max_position_weight"]})


class SyntheticEngine(BacktestEngine):
    def _build_calendar(self, tickers, start, end):
        return pd.DatetimeIndex(pd.to_datetime(["2024-01-30", "2024-01-31", "2024-02-01"]))

    def _load_price_panels(self, tickers, start, end):
        index = self._build_calendar(tickers, start, end)
        prices = pd.DataFrame({"AAA": [100.0, 100.0, 100.0], "BBB": [50.0, 50.0, 50.0]}, index=index)
        ohlcv = {
            ticker: pd.DataFrame({"close": prices[ticker], "trading_value": 1_000_000_000})
            for ticker in prices.columns
        }
        return prices, ohlcv

    def _load_fundamentals_panel(self, tickers, start, end):
        return {}

    def _load_benchmark(self, start, end):
        index = self._build_calendar([], start, end)
        return pd.Series([100.0, 110.0, 120.0], index=index)

    def _get_rebalance_universe(self, day):
        return ["AAA", "BBB"]


class RiskOffEngine(SyntheticEngine):
    def _load_benchmark(self, start, end):
        index = self._build_calendar([], start, end)
        return pd.Series([100.0, 90.0, 80.0], index=index)


class DrawdownEngine(SyntheticEngine):
    def _build_calendar(self, tickers, start, end):
        return pd.DatetimeIndex(
            pd.to_datetime(["2024-01-30", "2024-01-31", "2024-02-01", "2024-02-29"])
        )

    def _load_price_panels(self, tickers, start, end):
        index = self._build_calendar(tickers, start, end)
        prices = pd.DataFrame(
            {"AAA": [100.0, 100.0, 50.0, 50.0], "BBB": [50.0, 50.0, 50.0, 50.0]},
            index=index,
        )
        ohlcv = {
            ticker: pd.DataFrame({"close": prices[ticker], "trading_value": 1_000_000_000})
            for ticker in prices.columns
        }
        return prices, ohlcv

    def _load_benchmark(self, start, end):
        index = self._build_calendar([], start, end)
        return pd.Series([100.0, 100.0, 100.0, 100.0], index=index)


def test_engine_passes_configured_max_position_weight():
    strategy = RecordingStrategy()
    engine = SyntheticEngine(
        cache=None,
        strategy=strategy,
        execution_delay=0,
        freq="monthly",
        max_position_weight=0.07,
    )

    engine.run("20240130", "20240201", tickers=["AAA", "BBB"])

    assert strategy.calls
    assert strategy.calls[0]["max_position_weight"] == 0.07


def test_market_timing_blocks_new_entries_when_below_benchmark_sma():
    strategy = RecordingStrategy()
    engine = RiskOffEngine(
        cache=None,
        strategy=strategy,
        execution_delay=0,
        freq="monthly",
        use_market_timing=True,
        market_ma_window=2,
    )

    result = engine.run("20240130", "20240201", tickers=["AAA", "BBB"])

    assert not strategy.calls
    assert result.trades.empty


def test_drawdown_cooldown_allows_reentry_after_recovery_days():
    strategy = RecordingStrategy()
    engine = DrawdownEngine(
        cache=None,
        strategy=strategy,
        execution_delay=0,
        freq="monthly",
        initial_cash=100_000,
        max_drawdown=0.20,
        drawdown_recovery_days=1,
        max_position_weight=1.0,
    )

    result = engine.run("20240130", "20240229", tickers=["AAA", "BBB"])

    assert len(strategy.calls) == 2
    assert result.trades["side"].tolist() == ["BUY", "SELL", "BUY"]
