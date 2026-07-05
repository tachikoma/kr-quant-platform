from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from tqdm import tqdm

from krquant.data.cache import ParquetCache
from krquant.factors.multifactor import low_volatility, price_momentum, quality_proxy, score_cross_section, short_term_reversal, value_score


@dataclass(slots=True)
class MultifactorStrategy:
    """멀티팩터 전략.

    팩터 스코어링 순서:
        1. 각 티커의 OHLCV/재무 데이터를 panel(우선) 또는 cache(폴백)에서 조회
        2. 5개 팩터 계산: momentum, short_term_reversal, value, quality, low_volatility
        3. 최소 유동성 필터 적용 (min_avg_trading_value 미만 종목 제외)
        4. score_cross_section()으로 z-score 정규화 + 가중합
        5. top_n개 선택, 역변동성 가중(inverse-vol) 할당

    panel 인자:
        engine.run()에서 pre-load한 panels를 전달받는다.
        panel이 없으면 각각 self.cache.get_prices/get_fundamentals로 폴백한다.
    """

    cache: ParquetCache
    weights: dict[str, float]
    top_n: int = 30
    min_avg_trading_value: float | None = None
    hysteresis_buffer: int = 20

    def rank(self, tickers: list[str], asof: pd.Timestamp, lookback_start: pd.Timestamp, *, close_panel: pd.DataFrame | None = None, ohlcv_panel: dict[str, pd.DataFrame] | None = None, fund_panel: dict[str, pd.DataFrame] | None = None, fund_asof: pd.Timestamp | None = None) -> pd.DataFrame:
        """모든 티커에 대해 팩터 스코어를 계산하고 순위를 매긴다.

        close_panel: wide DataFrame (dates × tickers) — 제공 시 momentum/short_term_reversal/low_volatility를
                     벡터화 연산으로 일괄 계산한다. 없으면 per-ticker 순차 계산으로 폴백한다.
        fund_asof: 재무 데이터 조회 기준일 (기본값: asof와 동일).
                   재무 데이터 발표 지연을 반영하기 위해 asof보다 이전 날짜를 지정할 수 있다.
        """
        start = lookback_start.strftime("%Y%m%d")
        end = asof.strftime("%Y%m%d")
        fund_end = fund_asof.strftime("%Y%m%d") if fund_asof is not None else end

        # Phase 1: Vectorized price-based factors (wide close_panel)
        price_factors: pd.DataFrame | None = None
        if close_panel is not None:
            valid = [t for t in tickers if t in close_panel.columns]
            if valid:
                cp = close_panel.loc[start:end, valid]
                if not cp.empty and len(cp) >= 253:
                    momentum = cp.shift(21).pct_change(252, fill_method=None).iloc[-1]
                    str_vals = -cp.pct_change(21, fill_method=None).iloc[-1]
                    lv = -cp.pct_change(fill_method=None).tail(126).std()
                    lc = cp.iloc[-1]
                    price_factors = pd.DataFrame({
                        "momentum": momentum, "short_term_reversal": str_vals,
                        "low_volatility": lv, "last_close": lc,
                    })

        # Phase 2: Per-ticker liquidity filter + value/quality
        rows: list[dict] = []
        for ticker in tqdm(tickers, desc=f"rank {asof.date()}", leave=False, unit="ticker"):
            # Skip tickers not in close_panel if vectorized path is active
            if close_panel is not None and ticker not in close_panel.columns:
                continue

            if ohlcv_panel is not None and ticker in ohlcv_panel:
                prices = ohlcv_panel[ticker].loc[start:end] if not ohlcv_panel[ticker].empty else ohlcv_panel[ticker]
            else:
                prices = self.cache.get_prices(ticker, start, end, fetch_missing=False)
            if prices.empty or "close" not in prices.columns:
                continue

            # Liquidity filter
            if self.min_avg_trading_value is not None:
                if "trading_value" not in prices.columns and "volume" in prices.columns and "close" in prices.columns:
                    prices = prices.assign(trading_value=prices["volume"] * prices["close"])
                tv = prices.get("trading_value")
                if tv is None or tv.tail(60).mean() < self.min_avg_trading_value:
                    continue

            if fund_panel is not None and ticker in fund_panel:
                fundamentals = fund_panel[ticker]
                fundamentals = fundamentals.loc[start:fund_end] if not fundamentals.empty else fundamentals
            else:
                fundamentals = self.cache.get_fundamentals(ticker, start, fund_end, fetch_missing=False)

            # Build row — prefer vectorized price factors
            if price_factors is not None and ticker in price_factors.index:
                pf = price_factors.loc[ticker]
                row = {
                    "ticker": ticker,
                    "momentum": pf["momentum"],
                    "short_term_reversal": pf["short_term_reversal"],
                    "low_volatility": pf["low_volatility"],
                    "last_close": pf["last_close"],
                }
            else:
                row = {
                    "ticker": ticker,
                    "momentum": price_momentum(prices["close"]),
                    "short_term_reversal": short_term_reversal(prices["close"]),
                    "low_volatility": low_volatility(prices["close"]),
                    "last_close": prices["close"].iloc[-1],
                }

            row["value"] = value_score(fundamentals)
            row["quality"] = quality_proxy(fundamentals)
            rows.append(row)

        if not rows:
            return pd.DataFrame()
        return score_cross_section(pd.DataFrame(rows).set_index("ticker"), self.weights)

    def target_weights(self, tickers: list[str], asof: pd.Timestamp, lookback_start: pd.Timestamp, *, close_panel: pd.DataFrame | None = None, ohlcv_panel: dict[str, pd.DataFrame] | None = None, fund_panel: dict[str, pd.DataFrame] | None = None, fund_asof: pd.Timestamp | None = None, max_position_weight: float = 0.05, current_holdings: list[str] | None = None) -> pd.Series:
        """리밸런스 시점의 타겟 포트폴리오 비중을 반환한다.

        rank() 결과에서 top_n개를 선택하고 역변동성 가중(inverse-vol)을 할당한다.
        max_position_weight cap을 적용하며 초과분은 cap 미달 종목에 재분배한다.
        current_holdings가 주어지면 hysteresis를 적용하여 turnover를 줄인다:
          - 기존 보유 종목: top N + hysteresis_buffer 내에 있으면 유지
          - 신규 편입: top N - hysteresis_buffer 내에 있어야 진입
          - 빈 자리는 순위순으로 채움

        반환: Series (index=ticker, values=target_weight)
        """
        ranked = self.rank(tickers, asof, lookback_start, close_panel=close_panel, ohlcv_panel=ohlcv_panel, fund_panel=fund_panel, fund_asof=fund_asof)
        if ranked.empty:
            return pd.Series(dtype=float)

        if current_holdings is not None and self.hysteresis_buffer > 0:
            holding_set = set(current_holdings)
            keep_zone = self.top_n + self.hysteresis_buffer
            new_entry_zone = max(1, self.top_n - self.hysteresis_buffer)
            keep = ranked.head(keep_zone)
            kept_holdings = keep[keep.index.isin(holding_set)]
            new_candidates = ranked.head(new_entry_zone)
            new_entries = new_candidates[~new_candidates.index.isin(holding_set)]
            selected = pd.concat([kept_holdings, new_entries]).head(self.top_n)
            if len(selected) < self.top_n:
                remaining = ranked[~ranked.index.isin(selected.index)]
                selected = pd.concat([selected, remaining]).head(self.top_n)
        else:
            selected = ranked.head(self.top_n).copy()
        if "low_volatility" in selected.columns:
            vol = selected["low_volatility"].abs()
            # NaN이면 비NaN값의 중앙값으로 대체 (데이터 부족 초기 리밸런스 대비)
            m = vol.median(skipna=True)
            if pd.isna(m):
                m = 0.02  # 일평균 변동성 2% 기본값
            inv_vol = 1.0 / (vol.fillna(m) + 1e-10)
        else:
            inv_vol = pd.Series(1.0, index=selected.index)
        weights = inv_vol / inv_vol.sum()

        if max_position_weight > 0:
            capped = weights.clip(upper=max_position_weight)
            if max_position_weight * len(capped) >= 1.0:
                for _ in range(len(capped)):
                    deficit = 1.0 - capped.sum()
                    if deficit <= 1e-10:
                        break
                    under = capped < max_position_weight - 1e-10
                    if not under.any():
                        break
                    room = max_position_weight - capped[under]
                    add = room * (deficit / room.sum())
                    capped.loc[under] = (capped[under] + add).clip(upper=max_position_weight)
            weights = capped

        return pd.Series(weights.values, index=selected.index, name="target_weight")
