from __future__ import annotations

import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from tqdm import tqdm

logger = logging.getLogger(__name__)

from krquant.data.pykrx_source import PyKrxSource
from krquant.utils.dates import normalize_date


@dataclass(slots=True)
class ParquetCache:
    """Parquet 기반 증분 캐시.

    디스크 구조:
        root/prices/{ticker}.parquet      — OHLCV 일별 데이터
        root/fundamentals/{ticker}.parquet — 재무 일별 데이터
        root/universe/{date}_{market}_{limit}.parquet — 유니버스 스냅샷

    증분 캐시 전략 (_missing_ranges):
        요청 범위에서 기존 캐시의 앞/뒤로 누락된 구간만 pykrx API로 fetch.
        캐시 중간에 hole이 생기지 않는다고 가정 (pykrx가 연속 데이터를 반환하므로).
    """

    root: Path
    source: PyKrxSource

    def __post_init__(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "prices").mkdir(exist_ok=True)
        (self.root / "fundamentals").mkdir(exist_ok=True)
        (self.root / "universe").mkdir(exist_ok=True)
        (self.root / "index").mkdir(exist_ok=True)

    def _path(self, kind: str, ticker: str) -> Path:
        return self.root / kind / f"{ticker}.parquet"

    @staticmethod
    def _read(path: Path) -> pd.DataFrame:
        """Parquet 파일을 읽는다. 파일이 없으면 빈 DataFrame 반환."""
        if not path.exists():
            return pd.DataFrame()
        return pd.read_parquet(path)

    @staticmethod
    def _write(path: Path, df: pd.DataFrame) -> None:
        """DataFrame을 Parquet으로 저장한다. 중복 인덱스는 마지막 값으로 유지."""
        path.parent.mkdir(parents=True, exist_ok=True)
        df = df[~df.index.duplicated(keep="last")].sort_index()
        df.to_parquet(path)

    def _missing_ranges(self, cached: pd.DataFrame, start: str, end: str) -> list[tuple[str, str]]:
        """기존 캐시 대비 요청 범위에서 누락된 구간 목록을 반환한다.

        캐시가 비어 있으면 전체 범위가 누락.
        캐시가 있으면 캐시 범위의 앞쪽(start ~ min-1)과 뒤쪽(max+1 ~ end)을 각각 반환.
        """
        start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)
        if cached.empty:
            return [(normalize_date(start_ts), normalize_date(end_ts))]
        cached = cached.sort_index()
        ranges: list[tuple[str, str]] = []
        min_ts, max_ts = cached.index.min(), cached.index.max()
        if start_ts < min_ts:
            ranges.append((normalize_date(start_ts), normalize_date(min_ts - pd.Timedelta(days=1))))
        if end_ts > max_ts:
            ranges.append((normalize_date(max_ts + pd.Timedelta(days=1)), normalize_date(end_ts)))
        return [(s, e) for s, e in ranges if pd.Timestamp(s) <= pd.Timestamp(e)]

    def get_prices(self, ticker: str, start: str, end: str, refresh: bool = False, fetch_missing: bool = True) -> pd.DataFrame:
        """특정 티커의 OHLCV 데이터를 반환한다.

        refresh=True면 기존 캐시를 무시하고 전 기간을 다시 fetch한다.
        fetch_missing=False면 캐시에 없는 구간을 네트워크로 채우지 않고
        캐시된 데이터만 리턴한다 (백테스트 등 반복 실행 시 hang 방지용).
        """
        path = self._path("prices", ticker)
        cached = pd.DataFrame() if refresh else self._read(path)
        frames = [cached] if not cached.empty else []
        fetched_new = False
        if fetch_missing:
            for s, e in self._missing_ranges(cached, start, end):
                new_df = self.source.ohlcv(ticker, s, e)
                if not new_df.empty:
                    frames.append(new_df)
                    fetched_new = True
        out = pd.concat(frames).sort_index() if frames else pd.DataFrame()
        if not out.empty:
            if refresh or fetched_new:
                self._write(path, out)
            out = out.loc[pd.Timestamp(start):pd.Timestamp(end)]
        return out

    def get_fundamentals(self, ticker: str, start: str, end: str, refresh: bool = False, fetch_missing: bool = True) -> pd.DataFrame:
        """특정 티커의 재무 데이터를 반환한다.

        get_prices와 동일한 증분 캐시 로직을 사용한다.
        fetch_missing=False면 캐시만 읽고 네트워크 호출을 하지 않는다.
        """
        path = self._path("fundamentals", ticker)
        cached = pd.DataFrame() if refresh else self._read(path)
        frames = [cached] if not cached.empty else []
        fetched_new = False
        if fetch_missing:
            for s, e in self._missing_ranges(cached, start, end):
                new_df = self.source.fundamentals(ticker, s, e)
                if not new_df.empty:
                    frames.append(new_df)
                    fetched_new = True
        out = pd.concat(frames).sort_index() if frames else pd.DataFrame()
        if not out.empty:
            if refresh or fetched_new:
                self._write(path, out)
            out = out.loc[pd.Timestamp(start):pd.Timestamp(end)]
        return out

    def get_index(
        self,
        index_code: str,
        start: str,
        end: str,
        refresh: bool = False,
        fetch_missing: bool = True,
    ) -> pd.DataFrame:
        """특정 지수의 OHLCV 데이터를 반환한다. (증분 캐시)

        index_code: pykrx 지수 코드 (예: "1028" = KOSPI 200)
        """
        path = self.root / "index" / f"{index_code}.parquet"
        cached = pd.DataFrame() if refresh else self._read(path)
        frames = [cached] if not cached.empty else []
        if fetch_missing:
            for s, e in self._missing_ranges(cached, start, end):
                new_df = self.source.index_ohlcv(index_code, s, e)
                if not new_df.empty:
                    frames.append(new_df)
        out = pd.concat(frames).sort_index() if frames else pd.DataFrame()
        if not out.empty:
            if refresh or fetch_missing:
                self._write(path, out)
            out = out.loc[pd.Timestamp(start):pd.Timestamp(end)]
        return out

    def universe_exists(self, date: str, market: str, limit: int) -> bool:
        """특정 날짜의 유니버스 캐시가 존재하는지 확인한다."""
        path = self.root / "universe" / f"{date}_{market}_{limit}.parquet"
        return path.exists()

    def warm_index(self, index_code: str, start: str, end: str, refresh: bool = False) -> None:
        """지수 데이터를 캐시한다."""
        self.get_index(index_code, start, end, refresh=refresh)

    def build_universe(self, date: str, market: str, limit: int, fetch_missing: bool = True) -> pd.DataFrame:
        """특정 날짜 기준 유니버스를 빌드한다.

        시가총액 상위 limit개 종목을 선택하여 Parquet에 캐시한다.
        이미 캐시된 유니버스가 있으면 재사용한다.
        fetch_missing=False면 캐시가 없을 때 빈 DataFrame을 반환하고 네트워크 호출을 하지 않는다.
        """
        path = self.root / "universe" / f"{date}_{market}_{limit}.parquet"
        if path.exists():
            return pd.read_parquet(path)
        if not fetch_missing:
            return pd.DataFrame()
        try:
            df = self.source.market_cap(date, market=market)
        except Exception as exc:
            logger.warning("build_universe: market_cap failed for %s %s: %s", date, market, exc)
            return pd.DataFrame()
        if df.empty:
            return df
        sort_col = "market_cap" if "market_cap" in df.columns else df.columns[-1]
        df = df.sort_values(sort_col, ascending=False).head(limit).reset_index(drop=True)
        df.to_parquet(path)
        return df

    def warm_prices(self, tickers: list[str], start: str, end: str, refresh: bool = False, fetch_missing: bool = True) -> None:
        """여러 티커의 OHLCV 데이터를 병렬로 캐시한다.

        fetch_missing=False일 때는 캐시 읽기만 수행하고 네트워크 호출을 하지 않는다
        (백테스트 warm-up에서 사용).

        wait(FIRST_COMPLETED, timeout)으로 타임아웃을 적용하여
        pykrx API가 hang되는 티커가 있어도 전체 작업이 멈추지 않는다.
        """
        ok = 0
        ex = ThreadPoolExecutor(max_workers=8)
        try:
            futs = {ex.submit(self.get_prices, t, start, end, refresh=refresh, fetch_missing=fetch_missing): t for t in tickers}
            remaining = set(futs)
            with tqdm(total=len(futs), desc="prices", unit="ticker") as pbar:
                while remaining:
                    wait_timeout = 10 if not fetch_missing else None
                    done, not_done = wait(remaining, timeout=wait_timeout, return_when=FIRST_COMPLETED)
                    for f in done:
                        remaining.discard(f)
                        try:
                            df = f.result()
                            if not df.empty:
                                ok += 1
                        except Exception as exc:
                            ticker = futs[f]
                            tqdm.write(f"[WARN] price cache failed {ticker}: {exc}")
                        pbar.update(1)
                    if not done and not_done:
                        for f in not_done:
                            remaining.discard(f)
                            tqdm.write(f"[WARN] price cache timeout {futs[f]}")
                            pbar.update(1)
                        break
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        total = len(tickers)
        if ok < total:
            tqdm.write(f"prices done: {ok}/{total} cached ({total - ok} skipped)")

    def warm_fundamentals(self, tickers: list[str], start: str, end: str, refresh: bool = False, fetch_missing: bool = True) -> None:
        """여러 티커의 재무 데이터를 병렬로 캐시한다.
        
        fetch_missing=False일 때는 캐시 읽기만 수행한다.
        """
        ok = 0
        ex = ThreadPoolExecutor(max_workers=8)
        try:
            futs = {ex.submit(self.get_fundamentals, t, start, end, refresh=refresh, fetch_missing=fetch_missing): t for t in tickers}
            remaining = set(futs)
            with tqdm(total=len(futs), desc="fundamentals", unit="ticker") as pbar:
                while remaining:
                    wait_timeout = 10 if not fetch_missing else None
                    done, not_done = wait(remaining, timeout=wait_timeout, return_when=FIRST_COMPLETED)
                    for f in done:
                        remaining.discard(f)
                        try:
                            df = f.result()
                            if not df.empty:
                                ok += 1
                        except Exception as exc:
                            ticker = futs[f]
                            tqdm.write(f"[WARN] fundamental cache failed {ticker}: {exc}")
                        pbar.update(1)
                    if not done and not_done:
                        for f in not_done:
                            remaining.discard(f)
                            tqdm.write(f"[WARN] fundamental cache timeout {futs[f]}")
                            pbar.update(1)
                        break
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        total = len(tickers)
        if ok < total:
            tqdm.write(f"fundamentals done: {ok}/{total} cached ({total - ok} skipped)")
