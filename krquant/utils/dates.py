from __future__ import annotations

import pandas as pd


def normalize_date(value: str | pd.Timestamp) -> str:
    """날짜를 YYYYMMDD 문자열로 변환한다."""
    return pd.Timestamp(value).strftime("%Y%m%d")


def display_date(value: str | pd.Timestamp) -> str:
    """날짜를 YYYY-MM-DD 문자열로 변환한다."""
    return pd.Timestamp(value).strftime("%Y-%m-%d")


def month_end_trading_days(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """주어진 거래일 인덱스에서 각 월의 마지막 거래일만 추출한다. (호환성 유지)"""
    return rebalance_trading_days(index, "monthly")


def rebalance_trading_days(index: pd.DatetimeIndex, freq: str = "quarterly") -> pd.DatetimeIndex:
    """주어진 거래일 인덱스에서 리밸런스 기준일을 추출한다.

    freq: "monthly" — 매월 마지막 거래일
          "bimonthly" — 격월(짝수월) 마지막 거래일
          "quarterly" — 분기말(3/6/9/12월) 마지막 거래일
          "semiannual" — 반기말(6/12월) 마지막 거래일
    """
    if len(index) == 0:
        return index
    s = pd.Series(index=index, data=index)
    g = s.groupby([index.year, index.month])
    last_of_month = pd.DatetimeIndex(g.max())

    if freq == "monthly":
        return pd.DatetimeIndex(last_of_month)

    month_nums = pd.Series(last_of_month).dt.month
    if freq == "bimonthly":
        mask = month_nums % 2 == 0
    elif freq == "quarterly":
        mask = month_nums.isin([3, 6, 9, 12])
    elif freq == "semiannual":
        mask = month_nums.isin([6, 12])
    else:
        msg = f"freq must be monthly/bimonthly/quarterly/semiannual, got {freq!r}"
        raise ValueError(msg)
    return pd.DatetimeIndex(pd.Series(last_of_month)[mask])
