from __future__ import annotations

import logging
import socket
import time
from dataclasses import dataclass

import pandas as pd
import requests
from pykrx import stock

logger = logging.getLogger(__name__)

# pykrx 내부 HTTP 호출이 무한 대기하지 않도록 requests.Session.request에
# 기본 timeout을 주입한다. pykrx는 timeout 인자를 전달하지 않으므로
# 요청이 hang되면 스레드가 영원히 블록된다.
_original_request = requests.Session.request


def _request_with_timeout(self, method, url, **kwargs):
    kwargs.setdefault("timeout", 30)
    return _original_request(self, method, url, **kwargs)


requests.Session.request = _request_with_timeout


@dataclass(slots=True)
class PyKrxSource:
    """pykrx API 어댑터.

    pykrx의 각종 API(get_market_ohlcv_by_date 등)를 호출하고,
    결과를 영문 컬럼명으로 변환하여 반환한다.
    모든 public 메서드는 try/except로 감싸져 있어 부분 장애에 강건하다.

    polite_sleep: API 호출 간 대기 시간(초). Rate-limit 회피용.
    """

    polite_sleep: float = 0.15

    def __post_init__(self) -> None:
        socket.setdefaulttimeout(30)

    def tickers(self, date: str, market: str = "ALL") -> list[str]:
        """특정 날짜의 상장 티커 목록을 반환한다.

        market이 "ALL"이면 KOSPI + KOSDAQ 합집합을 반환한다.
        """
        try:
            if market == "ALL":
                return sorted(set(stock.get_market_ticker_list(date, market="KOSPI")) | set(stock.get_market_ticker_list(date, market="KOSDAQ")))
            return stock.get_market_ticker_list(date, market=market)
        except Exception as exc:
            logger.warning("failed to fetch tickers for %s on %s: %s", market, date, exc)
            return []

    def name(self, ticker: str) -> str:
        """티커의 종목명을 반환한다. 실패 시 티커 자체를 반환."""
        try:
            return stock.get_market_ticker_name(ticker)
        except Exception:
            return ticker

    def market_cap(self, date: str, market: str = "ALL") -> pd.DataFrame:
        """특정 날짜의 시가총액 데이터를 반환한다.

        반환 컬럼: ticker, market_cap, trading_value
        market이 "ALL"이면 KOSPI + KOSDAQ을 합쳐서 반환한다.
        """
        frames: list[pd.DataFrame] = []
        markets = ["KOSPI", "KOSDAQ"] if market == "ALL" else [market]
        for m in markets:
            try:
                df = stock.get_market_cap_by_ticker(date, market=m)
            except Exception as exc:
                logger.warning("failed to get market cap for %s on %s: %s", m, date, exc)
                df = pd.DataFrame()
            if df is not None and not df.empty:
                df = df.reset_index().rename(columns={"티커": "ticker"})
                frames.append(df)
            time.sleep(self.polite_sleep)
        if not frames:
            return pd.DataFrame()
        out = pd.concat(frames, ignore_index=True)
        out.columns = [str(c).lower() for c in out.columns]
        return out.rename(columns={"시가총액": "market_cap", "거래대금": "trading_value"})

    def ohlcv(self, ticker: str, start: str, end: str) -> pd.DataFrame:
        """특정 티커의 OHLCV 일별 데이터를 반환한다.

        반환 컬럼: open, high, low, close, volume, trading_value
        start/end: YYYYMMDD 형식 문자열
        """
        try:
            df = stock.get_market_ohlcv_by_date(start, end, ticker)
        except Exception as exc:
            logger.warning("failed to fetch ohlcv for %s: %s", ticker, exc)
            df = pd.DataFrame()
        time.sleep(self.polite_sleep)
        if df is None or df.empty:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume", "trading_value"])
        df = df.rename(columns={"시가": "open", "고가": "high", "저가": "low", "종가": "close", "거래량": "volume", "거래대금": "trading_value"})
        df.index = pd.to_datetime(df.index)
        if "trading_value" not in df.columns and "volume" in df.columns and "close" in df.columns:
            df["trading_value"] = df["volume"] * df["close"]
        return df[[c for c in ["open", "high", "low", "close", "volume", "trading_value"] if c in df.columns]].sort_index()

    def index_ohlcv(self, index_code: str, start: str, end: str) -> pd.DataFrame:
        """특정 지수의 OHLCV 일별 데이터를 반환한다.

        index_code: pykrx 지수 코드 (예: "1028" = KOSPI 200)
        반환 컬럼: close (종가)
        """
        try:
            df = stock.get_index_ohlcv_by_date(start, end, index_code)
        except Exception as exc:
            logger.warning("failed to fetch index ohlcv for %s: %s", index_code, exc)
            return pd.DataFrame(columns=["close"])
        time.sleep(self.polite_sleep)
        if df is None or df.empty:
            return pd.DataFrame(columns=["close"])
        col_map = {"종가": "close", "CLSPRC_IDX": "close"}
        for kr_name, en_name in col_map.items():
            if kr_name in df.columns:
                df = df.rename(columns={kr_name: en_name})
                break
        df.index = pd.to_datetime(df.index)
        return df[["close"]].sort_index() if "close" in df.columns else pd.DataFrame(columns=["close"])

    def fundamentals(self, ticker: str, start: str, end: str) -> pd.DataFrame:
        """특정 티커의 재무 일별 데이터를 반환한다.

        반환 컬럼: bps, per, pbr, eps, div, dps
        데이터가 없으면 빈 DataFrame을 반환하고 info 로그를 남긴다.
        """
        try:
            df = stock.get_market_fundamental_by_date(start, end, ticker)
        except Exception as exc:
            logger.warning("failed to fetch fundamentals for %s: %s", ticker, exc)
            df = pd.DataFrame()
        time.sleep(self.polite_sleep)
        if df is None or df.empty:
            logger.debug("no fundamentals for %s (%s ~ %s)", ticker, start, end)
            return pd.DataFrame(columns=["bps", "per", "pbr", "eps", "div", "dps"])
        df = df.rename(columns={"BPS": "bps", "PER": "per", "PBR": "pbr", "EPS": "eps", "DIV": "div", "DPS": "dps"})
        df.columns = [str(c).lower() for c in df.columns]
        df.index = pd.to_datetime(df.index)
        return df.sort_index()
