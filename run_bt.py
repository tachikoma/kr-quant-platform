"""Standalone backtest runner — bypasses pykrx import-time login."""
import os, sys
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()
os.environ.pop("KRX_ID", None)
os.environ.pop("KRX_PW", None)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from krquant.config import load_config
from krquant.data.cache import ParquetCache
from krquant.data.pykrx_source import PyKrxSource
from krquant.backtest.engine import BacktestEngine
from krquant.strategy.multifactor import MultifactorStrategy

cfg = load_config("config/config.yaml")
cache = ParquetCache(root=cfg.cache_dir, source=PyKrxSource())
start, end = "20160101", "20260430"
market, uni_size, top_n, cash = "ALL", 600, 30, 10_000_000

candidate = cache.build_universe(start, market, 900, fetch_missing=False)
tickers = candidate["ticker"].astype(str).tolist()
all_ts = set(tickers)
for f in sorted((cache.root / "universe").glob(f"*_{market}_{uni_size}.parquet")):
    df = cache._read(f)
    if not df.empty:
        all_ts.update(df["ticker"].astype(str).tolist())
expanded = sorted(all_ts)
print(f"pool: {len(expanded)} tickers")

strategy = MultifactorStrategy(cache=cache, weights=cfg.factor_weights, top_n=top_n,
    min_avg_trading_value=cfg.risk.min_avg_trading_value,
    hysteresis_buffer=cfg.risk.hysteresis_buffer)
mt = cfg.risk.market_timing
engine = BacktestEngine(cache=cache, strategy=strategy, fee_bps=cfg.fee_bps,
    slippage_bps=cfg.slippage_bps, initial_cash=cash,
    use_market_timing=mt.get("enabled", False),
    market_ma_window=mt.get("ma_window", 200),
    fundamental_lag_days=cfg.risk.fundamental_lag_days,
    execution_delay=cfg.risk.execution_delay, freq=cfg.rebalance,
    market=market, universe_size=uni_size, candidate_pool_size=len(expanded),
    benchmark=cfg.benchmark, max_position_weight=cfg.risk.max_position_weight,
    max_drawdown=cfg.risk.max_drawdown,
    drawdown_recovery_days=cfg.risk.drawdown_recovery_days,
    hysteresis_buffer=cfg.risk.hysteresis_buffer)

result = engine.run(start, end, tickers=expanded)
out = Path(cfg.output_dir) / f"bt_{start}_{end}"
out.mkdir(parents=True, exist_ok=True)
result.save(out)
for k, v in result.stats.items():
    print(f"  {k}: {v}")
