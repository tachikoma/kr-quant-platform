from __future__ import annotations

import numpy as np
import pandas as pd


def zscore(s: pd.Series) -> pd.Series:
    """Z-score 정규화. (x - mean) / std

    무한대 값은 NaN으로 변환 후 처리한다.
    표준편차가 0이거나 NaN이면 모든 값을 0으로 반환한다.
    """
    s = s.replace([np.inf, -np.inf], np.nan)
    if s.dropna().empty:
        return pd.Series(0.0, index=s.index)
    std = s.std(skipna=True)
    if std == 0 or np.isnan(std):
        return pd.Series(0.0, index=s.index)
    return (s - s.mean(skipna=True)) / std


def winsorize(s: pd.Series, lower: float = 0.05, upper: float = 0.95) -> pd.Series:
    """이상치 보정. 하위 lower%/상위 upper%로 클리핑한다."""
    if s.dropna().empty:
        return s
    lo, hi = s.quantile(lower), s.quantile(upper)
    return s.clip(lo, hi)
