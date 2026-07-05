from __future__ import annotations

import numpy as np
import pandas as pd


def perf_stats(equity: pd.Series, trades: pd.DataFrame | None = None) -> dict[str, float]:
    """포트폴리오 일별 가치 시계열로 성과 지표를 계산한다.

    계산 지표:
        - initial_equity / final_equity: 시작/최종 포트폴리오 가치
        - total_return: 전체 수익률
        - cagr: 연환산 수익률
        - mdd: 최대 낙폭 (Max Drawdown)
        - annualized_volatility: 연 변동성
        - sharpe: Sharpe ratio (무위험 수익률 미차감)
        - sortino: Sortino ratio (하방 변동성 기준)
        - calmar: CAGR / |MDD|
        - hit_ratio: 상승일 비율
        - turnover: (옵션) 연간 평균 회전율

    equity가 2개 미만인 경우 빈 dict를 반환한다.
    """
    equity = equity.dropna()
    if len(equity) < 2:
        return {}
    ret = equity.pct_change().dropna()
    years = max((equity.index[-1] - equity.index[0]).days / 365.25, 1e-9)
    total_return = equity.iloc[-1] / equity.iloc[0] - 1
    cagr = (equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1
    peak = equity.cummax()
    dd = equity / peak - 1
    vol = ret.std() * np.sqrt(252) if len(ret) > 1 else 0.0
    sharpe = (ret.mean() * 252) / vol if vol > 0 else 0.0

    downside = ret[ret < 0]
    downside_vol = downside.std() * np.sqrt(252) if len(downside) > 1 else 0.0
    sortino = (ret.mean() * 252) / downside_vol if downside_vol > 0 else 0.0

    calmar = cagr / abs(dd.min()) if dd.min() != 0 else 0.0

    hit_ratio = (ret > 0).sum() / max(len(ret), 1)

    stats = {
        "initial_equity": float(equity.iloc[0]),
        "final_equity": float(equity.iloc[-1]),
        "total_return": float(total_return),
        "cagr": float(cagr),
        "mdd": float(dd.min()),
        "annualized_volatility": float(vol),
        "sharpe": float(sharpe),
        "sortino": float(sortino),
        "calmar": float(calmar),
        "hit_ratio": float(hit_ratio),
    }

    if trades is not None and not trades.empty:
        avg_nav = equity.mean()
        total_traded = trades["amount"].sum()
        turnover = total_traded / avg_nav / years if avg_nav > 0 and years > 0 else 0.0
        stats["annual_turnover"] = float(turnover)

    return stats


def benchmark_stats(equity: pd.Series, benchmark: pd.Series, rf: float = 0.0) -> dict[str, float]:
    """KOSPI 200 등 벤치마크 대비 성과 지표를 계산한다.

    equity / benchmark: 일별 가치 시계열 (index=date)
    rf: 무위험 수익률 (연율, 기본 0%)

    반환: alpha(Jensen's alpha), beta, information_ratio, tracking_error, excess_return
    """
    common = equity.dropna().index.intersection(benchmark.dropna().index)
    if len(common) < 2:
        return {}
    eq = equity.loc[common].dropna()
    bm = benchmark.loc[common].dropna()
    eq_ret = eq.pct_change().dropna()
    bm_ret = bm.pct_change().dropna()
    common_ret = eq_ret.index.intersection(bm_ret.index)
    eq_ret = eq_ret.loc[common_ret]
    bm_ret = bm_ret.loc[common_ret]

    if len(eq_ret) < 2:
        return {}

    rf_daily = rf / 252
    eq_excess = eq_ret - rf_daily
    bm_excess = bm_ret - rf_daily

    beta = eq_excess.cov(bm_excess) / bm_excess.var() if bm_excess.var() > 0 else 0.0
    alpha = (eq_excess.mean() - beta * bm_excess.mean()) * 252
    excess_return = eq_ret.mean() * 252 - bm_ret.mean() * 252
    tracking_error = (eq_ret - bm_ret).std() * np.sqrt(252)
    info_ratio = excess_return / tracking_error if tracking_error > 0 else 0.0

    return {
        "beta": float(beta),
        "alpha": float(alpha),
        "excess_return": float(excess_return),
        "tracking_error": float(tracking_error),
        "information_ratio": float(info_ratio),
    }
