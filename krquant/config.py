from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator


class RiskConfig(BaseModel):
    """리스크 관리 설정.

    max_position_weight:   단일 종목 최대 비중 (0.05 = 5%)
    market_timing:         시장 타이밍 필터 설정 (enabled: 사용여부, ma_window: 이동평균 기간)
    fundamental_lag_days:  재무 데이터 지연 적용 일수 (60 = 2개월 lag)
    execution_delay:       리밸런스 시그널 → 실제 체결 지연 (0 = 당일, 1 = 익일)
    min_avg_trading_value: 최소 평균 거래대금 필터 (원 단위, None = 미사용)
    max_drawdown:          최대 손실 제한 (0.20 = 20% DD 초과 시 현금화)
    hysteresis_buffer:     Turnover 절감용 버퍼 (기존 종목이 top N+buffer 내에 있으면 유지)
    """

    max_position_weight: float = 0.05
    market_timing: dict = Field(default_factory=lambda: {"enabled": True, "ma_window": 200})
    fundamental_lag_days: int = 60
    execution_delay: int = 1
    min_avg_trading_value: float | None = None
    max_drawdown: float = 0.20
    drawdown_recovery_days: int = 180
    hysteresis_buffer: int = 20


class AppConfig(BaseModel):
    """애플리케이션 전체 설정. config/config.yaml 에서 로드하며,
    파일이 없으면 기본값으로 동작한다.

    cache_dir:      Parquet 캐시 저장 디렉토리
    output_dir:     백테스트 결과 저장 디렉토리
    market:         대상 시장 (KOSPI, KOSDAQ, ALL)
    universe_size:  유니버스 종목 수 (시가총액 상위 N개)
    top_n:          리밸런스당 매수 종목 수
    rebalance:      리밸런스 주기 ("monthly")
    fee_bps:        거래 수수료 (bp)
    slippage_bps:   슬리피지 (bp)
    factor_weights: 팩터 가중치 맵 (키: 팩터명, 값: 가중치)
    risk:           리스크 설정
    """

    cache_dir: Path = Path("cache")
    output_dir: Path = Path("outputs")
    market: str = "ALL"
    universe_size: int = 600
    top_n: int = 30
    rebalance: str = "quarterly"
    fee_bps: float = 15.0
    slippage_bps: float = 10.0
    factor_weights: dict[str, float] = Field(
        default_factory=lambda: {
            "momentum": 0.05,
            "short_term_reversal": 0.10,
            "value": 0.35,
            "quality": 0.25,
            "low_volatility": 0.25,
        }
    )
    risk: RiskConfig = Field(default_factory=RiskConfig)
    benchmark: str = "KOSPI200"
    candidate_pool_size: int = 900

    @field_validator("rebalance")
    @classmethod
    def _validate_rebalance(cls, v: str) -> str:
        allowed = {"monthly", "bimonthly", "quarterly", "semiannual"}
        if v not in allowed:
            msg = f"rebalance must be one of {allowed}, got {v!r}"
            raise ValueError(msg)
        return v


def load_config(path: str | Path = "config/config.yaml") -> AppConfig:
    """config.yaml 파일을 읽어 AppConfig 객체로 반환한다.

    파일이 없으면 기본 설정(AppConfig())을 반환한다.
    """
    p = Path(path)
    if not p.exists():
        return AppConfig()
    data: dict[str, Any] = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return AppConfig(**data)
