from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from tqdm import tqdm

from krquant.backtest.metrics import benchmark_stats, perf_stats
from krquant.data.cache import ParquetCache
from krquant.strategy.multifactor import MultifactorStrategy
from krquant.utils.dates import rebalance_trading_days

logger = logging.getLogger(__name__)

BENCHMARK_CODES: dict[str, str] = {"KOSPI200": "1028", "KOSPI": "1001", "KOSDAQ": "2001"}


def _resolve_benchmark_code(name: str) -> str:
    return BENCHMARK_CODES.get(name.upper(), name)


@dataclass(slots=True)
class BacktestResult:
    """백테스트 결과를 담는 데이터 클래스.

    equity: 일별 포트폴리오 가치 시계열
    benchmark_equity: 벤치마크 일별 가치 시계열 (옵션)
    trades: 거래 내역 DataFrame
    stats:  성과 지표 딕셔너리 (total_return, CAGR, MDD, Sharpe 등)
    """

    equity: pd.Series
    trades: pd.DataFrame
    stats: dict[str, float]
    benchmark_equity: pd.Series | None = None

    def save(self, output_dir: Path) -> None:
        """결과를 CSV 파일로 저장한다.

        - equity_curve.csv: 일별 포트폴리오 가치
        - benchmark_curve.csv: 벤치마크 일별 가치 (옵션)
        - trades.csv:       개별 거래 내역
        - summary.csv:      성과 지표 요약
        """
        output_dir.mkdir(parents=True, exist_ok=True)
        self.equity.rename("equity").to_csv(output_dir / "equity_curve.csv", encoding="utf-8-sig")
        if self.benchmark_equity is not None:
            self.benchmark_equity.rename("benchmark").to_csv(output_dir / "benchmark_curve.csv", encoding="utf-8-sig")
        self.trades.to_csv(output_dir / "trades.csv", index=False, encoding="utf-8-sig")
        pd.Series(self.stats).to_csv(output_dir / "summary.csv", header=["value"], encoding="utf-8-sig")


@dataclass(slots=True)
class BacktestEngine:
    """백테스팅 엔진.

    실행 전략:
        1. run() 시작 시점에 후보 풀(상위 candidate_pool_size)의 OHLCV/재무 데이터를 pre-load
        2. daily loop: price_panel에서 일별 종가 조회 → 포트폴리오 가치 계산
        3. rebalance day마다 동적 유니버스(당일 시가총액 top universe_size)를 산출하여
           strategy.target_weights() 호출
        4. sell → buy 순서로 포지션 조정

    동적 유니버스:
        - 리밸런스마다 cache.build_universe(day, market, universe_size)로 당일 top N 재산출
        - 사전 캐시된 universe snapshot이 없으면 빈 결과 → 리밸런스 생략
        - 백테스트 시작 전 krq cache-universe 명령으로 사전 캐시 필수

    벤치마크:
        - benchmark가 설정되면 시작 시점에 지수 데이터를 로드
        - 종료 시 benchmark_stats()로 alpha/beta/IR 계산
    """

    cache: ParquetCache
    strategy: MultifactorStrategy
    fee_bps: float = 15.0
    slippage_bps: float = 10.0
    initial_cash: float = 10_000_000.0
    use_market_timing: bool = True
    market_ma_window: int = 200
    fundamental_lag_days: int = 0
    execution_delay: int = 1
    freq: str = "quarterly"
    market: str = "ALL"
    universe_size: int = 600
    candidate_pool_size: int = 900
    benchmark: str | None = None
    max_position_weight: float = 0.05
    max_drawdown: float = 0.20
    drawdown_recovery_days: int = 180
    hysteresis_buffer: int = 20
    _dd_liquidation_day: pd.Timestamp | None = None

    def run(self, start: str, end: str, tickers: list[str] | None = None) -> BacktestResult:
        start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)

        if tickers is None:
            candidate = self._build_candidate_pool(start_ts)
        else:
            candidate = tickers

        calendar = self._build_calendar(candidate, start_ts, end_ts)
        if len(calendar) < 2:
            raise RuntimeError("No price calendar found. Run cache-prices first or check date range.")
        rebalance_days = set(rebalance_trading_days(calendar, self.freq))
        equity: list[tuple[pd.Timestamp, float]] = []
        trades: list[dict] = []
        cash = self.initial_cash
        positions: dict[str, float] = {}
        price_panel, ohlcv_panel = self._load_price_panels(candidate, start_ts, end_ts)
        fund_panel = self._load_fundamentals_panel(candidate, start_ts, end_ts)

        # Benchmark
        benchmark_equity = self._load_benchmark(start_ts, end_ts)

        peak_equity = self.initial_cash  # peak portfolio value (drawdown tracking)

        # Pre-compute market timing signal from the benchmark index, not raw stock prices.
        if self.use_market_timing:
            if benchmark_equity is None or benchmark_equity.empty:
                logger.warning("market timing disabled because benchmark data is unavailable")
                below_sma = None
            else:
                market_index = benchmark_equity.sort_index()
                market_sma = market_index.rolling(self.market_ma_window).mean()
                below_sma = market_index < market_sma
        else:
            below_sma = None

        calendar_list = list(calendar)
        pending_executions: dict[pd.Timestamp, pd.Series] = {}

        total_days = len(calendar_list)
        log_interval = max(1, total_days // 10)
        for i, raw_day in enumerate(calendar_list):
            day = pd.Timestamp(raw_day)
            if i > 0 and i % log_interval == 0:
                logger.info("backtest progress: %d / %d days (%.0f%%)", i, total_days, 100 * i / total_days)

            prices = price_panel.loc[day].dropna() if day in price_panel.index else pd.Series(dtype=float)
            port_value = cash + sum(qty * prices.get(t, 0.0) for t, qty in positions.items())
            equity.append((day, port_value))

            peak_equity = max(peak_equity, port_value)

            # Exit drawdown mode when cooldown expires — reset peak to current NAV
            # so the portfolio isn't trapped in drawdown forever after one deep loss
            if self._dd_liquidation_day is not None and (day - self._dd_liquidation_day).days >= self.drawdown_recovery_days:
                self._dd_liquidation_day = None
                peak_equity = port_value

            current_dd = port_value / peak_equity - 1.0

            # ---- Phase 0: Drawdown control (daily) ----
            if self.max_drawdown > 0 and current_dd < -self.max_drawdown:
                if positions:
                    cash = self._execute_trades(
                        cash,
                        positions,
                        pd.Series(dtype=float),
                        prices,
                        port_value,
                        trades,
                        day,
                    )
                if self._dd_liquidation_day is None:
                    self._dd_liquidation_day = day
                if (day - self._dd_liquidation_day).days < self.drawdown_recovery_days:
                    pending_executions.clear()
                    continue

            # Phase 0a: Drawdown recovery — time-based cooldown only
            drawdown_mode = (
                self._dd_liquidation_day is not None
                and (day - self._dd_liquidation_day).days < self.drawdown_recovery_days
            )

            # ---- Phase 1: Market timing filter (daily) ----
            if self.use_market_timing and below_sma is not None and not drawdown_mode:
                if day in below_sma.index and below_sma.loc[day]:
                    if positions:
                        cash = self._execute_trades(
                            cash,
                            positions,
                            pd.Series(dtype=float),
                            prices,
                            port_value,
                            trades,
                            day,
                        )
                    pending_executions.clear()
                    continue

            # ---- Phase 2: Execute pending delayed trades ----
            if day in pending_executions:
                targets = pending_executions.pop(day)
                pv = cash + sum(qty * prices.get(t, 0.0) for t, qty in positions.items())
                cash = self._execute_trades(cash, positions, targets, prices, pv, trades, day)

            if day not in rebalance_days or drawdown_mode:
                continue

            # ---- Phase 3: Dynamic universe for this rebalance day ----
            day_tickers = self._get_rebalance_universe(day)
            day_tickers = [t for t in day_tickers if t in price_panel.columns]
            if len(day_tickers) < 2:
                continue
            # ---- Phase 4: Compute new signal on rebalance day ----
            lookback_start = day - pd.DateOffset(days=420)
            fund_asof = (
                day - pd.DateOffset(days=self.fundamental_lag_days)
                if self.fundamental_lag_days > 0
                else None
            )
            targets = self.strategy.target_weights(
                day_tickers,
                day,
                lookback_start,
                close_panel=price_panel,
                ohlcv_panel=ohlcv_panel,
                fund_panel=fund_panel,
                fund_asof=fund_asof,
                max_position_weight=self.max_position_weight,
                current_holdings=list(positions.keys()) if self.hysteresis_buffer > 0 else None,
            )
            if targets.empty:
                continue

            if self.execution_delay > 0 and i + self.execution_delay < len(calendar_list):
                exec_day = calendar_list[i + self.execution_delay]
                pending_executions[exec_day] = targets
            else:
                pv = cash + sum(qty * prices.get(t, 0.0) for t, qty in positions.items())
                cash = self._execute_trades(cash, positions, targets, prices, pv, trades, day)

        eq = pd.Series(dict(equity)).sort_index()
        trades_df = pd.DataFrame(trades)
        stats = perf_stats(eq, trades_df)

        if benchmark_equity is not None and not benchmark_equity.empty:
            bm = benchmark_equity.reindex(eq.index).ffill().dropna()
            bm = bm / bm.iloc[0] * self.initial_cash
            bm_stats = benchmark_stats(eq, bm)
            stats.update(bm_stats)
        else:
            bm = None

        return BacktestResult(eq, trades_df, stats, benchmark_equity=bm)

    def _build_candidate_pool(self, start_ts: pd.Timestamp) -> list[str]:
        """백테스트 시작 시점의 후보 티커 풀을 반환한다.

        candidate_pool_size 만큼의 종목을 universe 캐시에서 조회한다.
        캐시가 없으면 빈 리스트 반환 (시작일 universe 사전 캐시 필요).
        """
        start_s = start_ts.strftime("%Y%m%d")
        pool = self.cache.build_universe(start_s, self.market, self.candidate_pool_size, fetch_missing=False)
        if pool.empty:
            logger.warning("candidate pool empty — falling back to universe_size=%d with fetch", self.universe_size)
            pool = self.cache.build_universe(start_s, self.market, self.candidate_pool_size, fetch_missing=True)
        tickers = pool["ticker"].astype(str).tolist() if "ticker" in pool.columns else pool.iloc[:, 0].astype(str).tolist()
        logger.info("candidate pool: %d tickers", len(tickers))
        return tickers

    def _get_rebalance_universe(self, day: pd.Timestamp) -> list[str]:
        """특정 날짜의 유니버스 (top universe_size) 를 캐시에서 읽어 반환한다.

        캐시가 없으면 빈 리스트를 반환한다 (리밸런스 생략).
        """
        day_s = day.strftime("%Y%m%d")
        df = self.cache.build_universe(day_s, self.market, self.universe_size, fetch_missing=False)
        if df.empty:
            return []
        return df["ticker"].astype(str).tolist() if "ticker" in df.columns else df.iloc[:, 0].astype(str).tolist()

    def _load_benchmark(self, start_ts: pd.Timestamp, end_ts: pd.Timestamp) -> pd.Series | None:
        """벤치마크 지수 데이터를 로드한다."""
        if self.benchmark is None:
            return None
        code = _resolve_benchmark_code(self.benchmark)
        start_s = start_ts.strftime("%Y%m%d")
        end_s = end_ts.strftime("%Y%m%d")
        try:
            df = self.cache.get_index(code, start_s, end_s, fetch_missing=False)
            if df.empty or "close" not in df.columns:
                logger.warning("benchmark %s returned empty data", self.benchmark)
                return None
            return df["close"].sort_index()
        except Exception as exc:
            logger.warning("failed to load benchmark %s: %s", self.benchmark, exc)
            return None

    def _execute_trades(self, cash: float, positions: dict[str, float], targets: pd.Series, prices: pd.Series, port_value: float, trades: list[dict], day: pd.Timestamp) -> float:
        """타겟 비중에 맞게 포지션을 조정한다. positions를 in-place 수정하고 cash를 반환한다."""
        target_values = targets * port_value
        all_names = sorted(set(positions) | set(target_values.index))
        cost_rate = (self.fee_bps + self.slippage_bps) / 10_000
        for ticker in all_names:
            price = prices.get(ticker)
            if price is None or pd.isna(price) or price <= 0:
                continue
            current_qty = positions.get(ticker, 0.0)
            current_value = current_qty * price
            target_value = float(target_values.get(ticker, 0.0))
            diff_value = target_value - current_value
            if abs(diff_value) < 10_000:
                continue
            if diff_value > 0:
                buy_value = min(diff_value, cash / (1 + cost_rate))
                qty = buy_value / price
                fee = buy_value * cost_rate
                cash -= buy_value + fee
                positions[ticker] = positions.get(ticker, 0.0) + qty
                side = "BUY"
                amount = buy_value
            else:
                sell_value = min(-diff_value, current_value)
                qty = sell_value / price
                fee = sell_value * cost_rate
                cash += sell_value - fee
                positions[ticker] = max(0.0, positions.get(ticker, 0.0) - qty)
                side = "SELL"
                amount = sell_value
            trades.append({"date": day.date().isoformat(), "ticker": ticker, "side": side, "price": float(price), "qty": float(qty), "amount": float(amount), "fee_slippage": float(fee)})
        stale = [t for t, q in positions.items() if q <= 1e-9]
        for t in stale:
            del positions[t]
        return cash

    def _build_calendar(self, tickers: list[str], start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
        """전체 백테스트 기간의 거래일 달력을 생성한다.

        유니버스 후보 풀에서 교집합 거래일이 가장 긴 티커 기준.
        벤치마크(KOSPI 200) 데이터가 있으면 그 인덱스를 우선 사용.
        """
        if self.benchmark is not None:
            code = _resolve_benchmark_code(self.benchmark)
            start_s = start.strftime("%Y%m%d")
            end_s = end.strftime("%Y%m%d")
            try:
                df = self.cache.get_index(code, start_s, end_s, fetch_missing=False)
                if not df.empty:
                    return pd.DatetimeIndex(df.index)
            except Exception:
                pass

        for ticker in tickers[:30]:
            if not self.cache._path("prices", ticker).exists():
                continue
            df = self.cache.get_prices(ticker, start.strftime("%Y%m%d"), end.strftime("%Y%m%d"), fetch_missing=False)
            if not df.empty:
                return pd.DatetimeIndex(df.index)
        return pd.DatetimeIndex([])

    def _load_price_panels(self, tickers: list[str], start: pd.Timestamp, end: pd.Timestamp) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
        start_s = start.strftime("%Y%m%d")
        end_s = end.strftime("%Y%m%d")

        def load_one(ticker: str):
            if not self.cache._path("prices", ticker).exists():
                return None, None
            df = self.cache.get_prices(ticker, start_s, end_s, fetch_missing=False)
            if df.empty:
                return None, None
            close = df["close"] if "close" in df.columns else None
            return close, df

        price_cols: dict[str, pd.Series] = {}
        ohlcv_panel: dict[str, pd.DataFrame] = {}
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(load_one, t): t for t in tickers}
            for f in tqdm(as_completed(futs), total=len(futs), desc="loading prices", unit="ticker"):
                close, df = f.result()
                if close is not None:
                    price_cols[futs[f]] = close
                if df is not None:
                    ohlcv_panel[futs[f]] = df

        price_panel = pd.DataFrame(price_cols).sort_index()
        return price_panel, ohlcv_panel

    def _load_fundamentals_panel(self, tickers: list[str], start: pd.Timestamp, end: pd.Timestamp) -> dict[str, pd.DataFrame]:
        start_s = start.strftime("%Y%m%d")
        end_s = end.strftime("%Y%m%d")

        def load_one(ticker: str):
            if not self.cache._path("fundamentals", ticker).exists():
                return None
            df = self.cache.get_fundamentals(ticker, start_s, end_s, fetch_missing=False)
            return df if not df.empty else None

        panel: dict[str, pd.DataFrame] = {}
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(load_one, t): t for t in tickers}
            for f in tqdm(as_completed(futs), total=len(futs), desc="loading fundamentals", unit="ticker"):
                df = f.result()
                if df is not None:
                    panel[futs[f]] = df
        return panel
