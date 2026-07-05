from __future__ import annotations

from pathlib import Path

import pandas as pd
import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

load_dotenv()

from krquant.backtest.engine import BacktestEngine, _resolve_benchmark_code
from krquant.config import load_config

KOSPI200_CODE = "1028"
from krquant.data.cache import ParquetCache
from krquant.data.pykrx_source import PyKrxSource
from krquant.strategy.multifactor import MultifactorStrategy
from krquant.utils.dates import rebalance_trading_days

app = typer.Typer(help="Korean stock quant platform")
console = Console()


def _ensure_universe_snapshots(
    cache: ParquetCache,
    start: str,
    end: str,
    market: str,
    universe_size: int,
    freq: str,
    tickers: list[str],
) -> int:
    """백테스트에 필요한 모든 리밸런스일 universe 스냅샷을 보장한다.

    이미 캐시된 스냅샷은 빨리 스킵하고, 누락된 것만 네트워크에서 fetch한다.
    tickers: 달력 구축용 후보 티커 (price 캐시가 있어야 함).
    반환: 캐시된(존재하는) 스냅샷 수.
    """
    start_ts, end_ts = pd.Timestamp(start), pd.Timestamp(end)

    calendar = None
    for t in tickers[:30]:
        df = cache.get_prices(t, start, end, fetch_missing=False)
        if not df.empty:
            calendar = pd.DatetimeIndex(df.index)
            break
    if calendar is None or len(calendar) == 0:
        return 0

    rebalance_days = rebalance_trading_days(calendar, freq)
    rebalance_days = [d for d in rebalance_days if start_ts <= d <= end_ts]

    ok = 0
    for d in rebalance_days:
        day_s = d.strftime("%Y%m%d")
        df = cache.build_universe(day_s, market, universe_size, fetch_missing=True)
        if not df.empty:
            ok += 1
    return ok


def make_cache(config_path: str) -> tuple[ParquetCache, object]:
    """설정 파일을 읽고 ParquetCache 인스턴스를 생성한다."""
    cfg = load_config(config_path)
    cache = ParquetCache(root=cfg.cache_dir, source=PyKrxSource())
    return cache, cfg


@app.command("universe")
def universe(
    date: str = typer.Option(..., help="YYYYMMDD"),
    market: str = typer.Option("ALL", help="KOSPI, KOSDAQ, ALL"),
    limit: int = typer.Option(600),
    config: str = typer.Option("config/config.yaml"),
):
    """지정된 날짜의 유니버스(시가총액 상위 N개 종목)를 조회한다."""
    cache, _ = make_cache(config)
    df = cache.build_universe(date, market, limit)
    if df.empty:
        console.print("[yellow]universe is empty[/yellow]")
        raise typer.Exit(code=1)
    console.print(df.head(20))


@app.command("cache-prices")
def cache_prices(
    start: str = typer.Option(..., help="YYYYMMDD"),
    end: str = typer.Option(..., help="YYYYMMDD"),
    market: str = typer.Option("ALL"),
    limit: int = typer.Option(600),
    universe_date: str | None = typer.Option(None),
    refresh: bool = typer.Option(False),
    config: str = typer.Option("config/config.yaml"),
):
    """유니버스 티커들의 OHLCV 데이터를 Parquet에 캐시한다."""
    cache, _ = make_cache(config)
    universe_date = universe_date or end
    uni = cache.build_universe(universe_date, market, limit)
    if uni.empty:
        console.print("[yellow]universe is empty — nothing to cache[/yellow]")
        raise typer.Exit(code=1)
    tickers = uni["ticker"].astype(str).tolist() if "ticker" in uni.columns else uni.iloc[:, 0].astype(str).tolist()
    cache.warm_prices(tickers, start, end, refresh=refresh)
    console.print(f"[green]cached prices:[/green] {len(tickers)} tickers")


@app.command("cache-fundamentals")
def cache_fundamentals(
    start: str = typer.Option(..., help="YYYYMMDD"),
    end: str = typer.Option(..., help="YYYYMMDD"),
    market: str = typer.Option("ALL"),
    limit: int = typer.Option(600),
    universe_date: str | None = typer.Option(None),
    refresh: bool = typer.Option(False),
    config: str = typer.Option("config/config.yaml"),
):
    """유니버스 티커들의 재무 데이터를 Parquet에 캐시한다."""
    cache, _ = make_cache(config)
    universe_date = universe_date or end
    uni = cache.build_universe(universe_date, market, limit)
    if uni.empty:
        console.print("[yellow]universe is empty — nothing to cache[/yellow]")
        raise typer.Exit(code=1)
    tickers = uni["ticker"].astype(str).tolist() if "ticker" in uni.columns else uni.iloc[:, 0].astype(str).tolist()
    cache.warm_fundamentals(tickers, start, end, refresh=refresh)
    console.print(f"[green]cached fundamentals:[/green] {len(tickers)} tickers")


@app.command("cache-universe")
def cache_universe(
    start: str = typer.Option(..., help="YYYYMMDD"),
    end: str = typer.Option(..., help="YYYYMMDD"),
    market: str = typer.Option("ALL"),
    universe_size: int = typer.Option(600),
    candidate_pool_size: int = typer.Option(900),
    freq: str = typer.Option("quarterly", help="monthly, bimonthly, quarterly"),
    config: str = typer.Option("config/config.yaml"),
):
    """백테스트 기간의 모든 리밸런스일 유니버스를 사전 캐시한다.

    동적 유니버스 백테스트 실행 전에 반드시 실행해야 한다.
    시작일 기준 candidate_pool_size + 각 리밸런스일 기준 universe_size 유니버스를 캐시한다.
    """
    cache, _ = make_cache(config)

    cand = cache.build_universe(start, market, candidate_pool_size, fetch_missing=True)
    if cand.empty:
        console.print("[yellow]candidate pool universe returned empty — cannot proceed[/yellow]")
        raise typer.Exit(code=1)
    console.print(f"[green]cached candidate pool:[/green] {start} top {candidate_pool_size}")

    tickers = cand["ticker"].astype(str).tolist() if "ticker" in cand.columns else cand.iloc[:, 0].astype(str).tolist()
    n_snaps = _ensure_universe_snapshots(cache, start, end, market, universe_size, freq, tickers)
    console.print(f"[green]cached:[/green] {n_snaps} rebalance universes")


@app.command("cache-benchmark")
def cache_benchmark(
    start: str = typer.Option(..., help="YYYYMMDD"),
    end: str = typer.Option(..., help="YYYYMMDD"),
    index_code: str = typer.Option(KOSPI200_CODE, help="pykrx index code (1028 = KOSPI200)"),
    config: str = typer.Option("config/config.yaml"),
):
    """벤치마크 지수 데이터를 캐시한다."""
    cache, _ = make_cache(config)
    cache.warm_index(index_code, start, end)
    console.print(f"[green]cached benchmark:[/green] index={index_code}")


@app.command("backtest")
def backtest(
    start: str = typer.Option(..., help="YYYYMMDD"),
    end: str = typer.Option(..., help="YYYYMMDD"),
    market: str = typer.Option("ALL"),
    universe_size: int = typer.Option(600),
    top_n: int = typer.Option(30),
    initial_cash: float = typer.Option(10_000_000),
    candidate_pool_size: int = typer.Option(900),
    config: str = typer.Option("config/config.yaml"),
):
    """멀티팩터 백테스팅을 실행한다.

    순서: 후보 풀 데이터 캐시预热 → 엔진 실행(동적 유니버스) → 결과 저장/출력
    """
    cache, cfg = make_cache(config)

    candidate_pool_size = candidate_pool_size or cfg.candidate_pool_size

    # Build candidate pool
    console.print("[dim]building candidate pool...[/dim]")
    candidate = cache.build_universe(start, market, candidate_pool_size, fetch_missing=True)
    if candidate.empty:
        console.print("[yellow]candidate pool is empty — cannot run backtest[/yellow]")
        raise typer.Exit(code=1)
    tickers = candidate["ticker"].astype(str).tolist() if "ticker" in candidate.columns else candidate.iloc[:, 0].astype(str).tolist()

    # Warm initial prices (needed for calendar in _ensure_universe_snapshots)
    console.print("[dim]warming initial prices...[/dim]")
    cache.warm_prices(tickers, start, end, fetch_missing=True)

    # Ensure universe snapshots FIRST so we know all tickers across rebalance days
    console.print("[dim]ensuring universe snapshots...[/dim]")
    n_snaps = _ensure_universe_snapshots(cache, start, end, market, universe_size, cfg.rebalance, tickers)
    console.print(f"[dim]universe snapshots:[/dim] {n_snaps} rebalance days")

    # Expand candidate pool to union of all rebalance universe tickers (100% coverage)
    uni_dir = cache.root / "universe"
    all_ticker_set = set(tickers)
    for f in sorted(uni_dir.glob(f"*_{market}_{universe_size}.parquet")):
        df = pd.read_parquet(f)
        all_ticker_set.update(df["ticker"].astype(str).tolist())
    expanded = sorted(all_ticker_set)
    if len(expanded) > len(tickers):
        console.print(f"[dim]expanded candidate pool:[/dim] {len(expanded)} tickers (from {len(tickers)})")

    # Warm prices and fundamentals for the expanded pool
    console.print("[dim]warming price cache...[/dim]")
    cache.warm_prices(expanded, start, end, fetch_missing=True)
    console.print("[dim]warming fundamental cache...[/dim]")
    cache.warm_fundamentals(expanded, start, end, fetch_missing=True)
    console.print("[dim]warming benchmark...[/dim]")
    bm_code = _resolve_benchmark_code(cfg.benchmark)
    cache.warm_index(bm_code, start, end)

    strategy = MultifactorStrategy(
        cache=cache,
        weights=cfg.factor_weights,
        top_n=top_n,
        min_avg_trading_value=cfg.risk.min_avg_trading_value,
        hysteresis_buffer=cfg.risk.hysteresis_buffer,
    )
    mt = cfg.risk.market_timing
    engine = BacktestEngine(
        cache=cache, strategy=strategy,
        fee_bps=cfg.fee_bps, slippage_bps=cfg.slippage_bps,
        initial_cash=initial_cash,
        use_market_timing=mt.get("enabled", False),
        market_ma_window=mt.get("ma_window", 200),
        fundamental_lag_days=cfg.risk.fundamental_lag_days,
        execution_delay=cfg.risk.execution_delay,
        freq=cfg.rebalance,
        market=market,
        universe_size=universe_size,
        candidate_pool_size=candidate_pool_size,
        benchmark=cfg.benchmark,
        max_position_weight=cfg.risk.max_position_weight,
        max_drawdown=cfg.risk.max_drawdown,
        drawdown_recovery_days=cfg.risk.drawdown_recovery_days,
        hysteresis_buffer=cfg.risk.hysteresis_buffer,
    )
    result = engine.run(start, end, tickers=expanded)
    out_dir = Path(cfg.output_dir) / f"bt_{start}_{end}"
    result.save(out_dir)

    table = Table(title="Backtest Summary")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    for k, v in result.stats.items():
        table.add_row(k, f"{v:,.4f}")
    console.print(table)
    console.print(f"[green]saved:[/green] {out_dir}")


@app.command("show-summary")
def show_summary(path: str):
    """저장된 백테스트 요약 CSV를 출력한다."""
    s = pd.read_csv(path, index_col=0)
    console.print(s)


if __name__ == "__main__":
    app()
