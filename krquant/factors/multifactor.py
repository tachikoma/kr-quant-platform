from __future__ import annotations

import pandas as pd

from krquant.factors.core import winsorize, zscore


def price_momentum(close: pd.Series, lookback: int = 252, skip: int = 21) -> float:
    """가격 모멘텀 (12-1개월 표준). skip 기간 후 lookback일 수익률.

    close 길이가 lookback + skip보다 짧으면 NaN 반환.
    """
    if len(close.dropna()) < lookback + skip:
        return float("nan")
    return close.shift(skip).pct_change(lookback, fill_method=None).iloc[-1]


def short_term_reversal(close: pd.Series, lookback: int = 21) -> float:
    """단기 리버설. 최근 lookback일 수익률의 음수.

    한국 시장에서 단기(1~4주) 리버설 효과가 강하므로
    수익률이 높았던 종목에 음수 점수를 부여한다.
    """
    if len(close.dropna()) < lookback:
        return float("nan")
    return -close.pct_change(lookback, fill_method=None).iloc[-1]


def low_volatility(close: pd.Series, lookback: int = 126) -> float:
    """저변동성. lookback일 일별 수익률 표준편차의 음수.

    변동성이 낮을수록 높은 점수(음수 부호).
    """
    ret = close.pct_change(fill_method=None).dropna()
    if len(ret) < lookback:
        return float("nan")
    return -ret.tail(lookback).std()


def value_score(fund_df: pd.DataFrame) -> float:
    """가치 점수. 1/PER, 1/PBR, 배당수익률(div)의 평균.

    PER/PBR이 모두 양수일 때만 계산.
    하나만 가능하면 단일값 사용, 둘 다 불가능하면 NaN.
    """
    if fund_df.empty:
        return float("nan")
    last = fund_df.iloc[-1]
    parts = []
    if "per" in fund_df.columns and pd.notna(last.get("per")) and last.get("per") > 0:
        parts.append(1 / float(last.get("per")))
    if "pbr" in fund_df.columns and pd.notna(last.get("pbr")) and last.get("pbr") > 0:
        parts.append(1 / float(last.get("pbr")))
    if "div" in fund_df.columns and pd.notna(last.get("div")) and last.get("div") > 0:
        parts.append(float(last.get("div")) / 100)
    if not parts:
        return float("nan")
    return sum(parts) / len(parts)


def quality_proxy(fund_df: pd.DataFrame) -> float:
    """퀄리티 점수 (ROE proxy). EPS / BPS.

    pykrx 일별 재무 데이터는 ROE/ROIC를 직접 제공하지 않으므로
    EPS/BPS를 ROE의 근사치로 사용한다.

    BPS가 0 이하인 기업 (자본잠식)은 NaN을 반환하여 포트폴리오에서 제외한다.
    """
    if fund_df.empty:
        return float("nan")
    last = fund_df.iloc[-1]
    eps = last.get("eps")
    bps = last.get("bps")
    if pd.isna(eps) or pd.isna(bps) or bps <= 0:
        return float("nan")
    return float(eps) / float(bps)


def score_cross_section(raw: pd.DataFrame, weights: dict[str, float]) -> pd.DataFrame:
    """크로스섹션 팩터 결합.

    1. 각 팩터 컬럼에 winsorize(5%~95%) 적용
    2. z-score 정규화
    3. 가중치로 weighted sum → score 컬럼
    4. score 내림차순 정렬
    """
    out = raw.copy()
    factor_cols = [c for c in weights if c in out.columns]
    for col in factor_cols:
        out[f"{col}_z"] = zscore(winsorize(out[col]))
    out["score"] = 0.0
    for col in factor_cols:
        out["score"] += weights[col] * out[f"{col}_z"].fillna(0)
    return out.sort_values("score", ascending=False)
