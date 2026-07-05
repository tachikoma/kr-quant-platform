# AGENTS.md

한국 주식 퀀트 백테스팅 플랫폼. 상세 아키텍처는 `README.md` 참고. 단, 아래 내용이
README와 충돌하면 **본 파일과 소스 코드를 따를 것** (README 일부 섹션이 코드보다 오래됨).

## 개발 명령

```bash
uv pip install -e ".[dev]"      # pip install -e ".[dev]" 도 가능
ruff check krquant/ tests/      # line-length 100, py311
pytest                          # testpaths=tests
```

- CLI 진입점 `krq` (typer). **반드시 저장소 루트에서 실행** — 기본 config 경로가
  `config/config.yaml` (상대 경로).
- CI · pre-commit · 릴리스 워크플로우 없음. 브랜치 `master`.

## 환경 변수 / 인증

- `.env`에 `KRX_ID` / `KRX_PW` 필요 (pykrx 세션용). `.env`는 gitignore됨 —
  커밋·로그 출력 금지.
- 데이터 CLI(`universe`, `cache-prices`, `cache-fundamentals`, `cache-universe`,
  `cache-benchmark`, `backtest`)는 모두 KRX 인증 필요. `pytest`는 자격증명 없이
  동작(팩터 수학만 검증).

## import 순서 규칙 (가장 중요)

`krquant/cli.py`는 모듈 최상단에서 `load_dotenv()`를 **먼저** 호출한 뒤
`krquant.*`(pykrx 포함)를 import한다. pykrx의 `auth.py`가 모듈 로드 시점에
`os.getenv("KRX_ID")`를 기본 인자로 평가하기 때문. pykrx를 import하는 새
진입점/스크립트는 반드시 `load_dotenv()`를 먼저 호출할 것.

## 아키텍처 노트 (README보다 정확)

### 팩터 함수

`krquant/factors/multifactor.py` (전략 2026-07-04 업데이트):

| 팩터 | 함수 | 기본 파라미터 | 설명 |
|---|---|---|---|
| momentum | `price_momentum` | lookback=252, skip=21 | 12-1개월 모멘텀 (skip 1개월) |
| 단기 리버설 | `short_term_reversal` | lookback=21 | 최근 1개월 수익률 음수 |
| value | `value_score` | — | `(1/PER + 1/PBR + div/100)/N` (배당 포함) |
| quality | `quality_proxy` | — | EPS/BPS (ROE 근사) |
| low_volatility | `low_volatility` | lookback=126 | 126일 수익률 std 음수 |
| 스코어링 | `score_cross_section` | — | winsorize(5~95%) → z-score → 가중합 |

`liquidity` 함수는 **제거됨** (팩터 결합에서 제외, 최소 유동성 필터로 대체).
`zscore`/`winsorize`는 `krquant/factors/core.py`.

### Strategy

`krquant/strategy/multifactor.py`의 `MultifactorStrategy` 클래스:
- `rank()`: 5개 팩터(momentum, short_term_reversal, value, quality, low_volatility) 계산
  + `min_avg_trading_value` 필터
- `target_weights()`: top_n 선택 후 **역변동성 가중(inverse-vol)** + `max_position_weight` cap 적용

### 설정 스키마

`krquant/config.py` · `config/config.yaml` 기준. 주요 키:

| 키 | 타입 | 기본값 | 설명 |
|---|---|---|---|
| `rebalance` | str | `quarterly` | `monthly`/`bimonthly`/`quarterly` |
| `factor_weights` | dict | momentum 0.25, short_term_reversal 0.15, value 0.25, quality 0.20, low_volatility 0.20 | |
| `risk.max_position_weight` | float | 0.05 | 단일 종목 최대 5% |
| `risk.execution_delay` | int | 1 | 시그널→체결 지연(0=당일, 1=익일) |
| `risk.min_avg_trading_value` | float\|null | 500_000_000 | 60일 평균 거래대금 필터(원) |
| `risk.fundamental_lag_days` | int | 60 | 재무 데이터 지연 일수 |
| `risk.market_timing` | dict | enabled=false, ma_window=200 | |
| `risk.max_drawdown` | float | 0.35 | 최대 손실 35% 초과 시 현금 전환 |
| `risk.drawdown_recovery_days` | int | 180 | 손실 복원 180일 초과 시 종료 |
| `risk.hysteresis_buffer` | int | 20 | 리밸런스 재진입 완충 일수 |
| `benchmark` | str | KOSPI200 | 벤치마크 지수명 |
| `candidate_pool_size` | int | 900 | 패널 pre-load 티커 수 |

### 백테스트 엔진

`krquant/backtest/engine.py`에 `BacktestEngine` + `BacktestResult` 동시 포함.

**동적 유니버스**: 리밸런스마다 당일의 universe 스냅샷을 읽어 top N 종목을 재산출.
백테스트 전 `krq cache-universe`로 사전 캐시 필요. 후보 풀(900종목)의 price/fund
패널만 pre-load → 재산출된 유니버스가 후보 풀 내에 있으면 추가 로딩 없음.

**벤치마크**: KOSPI 200(코드 1028) 지수 데이터를 `cache/index/`에 캐시.
백테스트 마지막에 alpha/beta/information_ratio 계산.

**거래일 달력**: 벤치마크 지수 거래일 우선, 없으면 후보 풀 첫 30개 티커 중
가장 먼저 발견된 캐시 사용.

**성과 지표** (`krquant/backtest/metrics.py`):

- `perf_stats`: Sharpe, Sortino, CAGR, MDD, Calmar, hit_ratio, annual_turnover
- `benchmark_stats`: alpha, beta, excess_return, tracking_error, information_ratio

### CLI 명령

| 명령 | 설명 |
|---|---|
| `krq backtest` | 멀티팩터 백테스팅 실행. 동적 유니버스 + 벤치마크 포함 |
| `krq cache-universe` | 백테스트 기간 모든 리밸런스일 universe 사전 캐시 |
| `krq cache-benchmark` | 벤치마크 지수 데이터 캐시 |
| `krq universe` | 특정일 universe 조회 |
| `krq cache-prices` | OHLCV 데이터 캐시 |
| `krq cache-fundamentals` | 재무 데이터 캐시 |
| `krq show-summary` | 저장된 요약 출력 |

## 캐시 / 백테스트 운영 규칙

- `cache/` · `outputs/`는 gitignore됨 — 데이터·결과 커밋 금지.
- **백테스트는 네트워크 미호출**: `BacktestEngine`이 `fetch_missing=False`로
  parquet 캐시만 읽음. 운영 순서:
  1. `krq cache-universe` (동적 유니버스 사전 캐시)
  2. `krq cache-prices` + `krq cache-fundamentals`
  3. `krq cache-benchmark`
  4. `krq backtest`
  미수행 시 `RuntimeError` 또는 빈 리밸런스.
- 증분 캐시(`_missing_ranges`)는 캐시의 **앞/뒤 gap만** 채움. 중간 hole은 탐지
  안 함. 전체 재수집은 `--refresh`.
- pykrx 호출마다 0.15초 sleep(rate-limit). 600종목 warm-up은 수분 소요. 개별
  티커 실패는 빈 DataFrame 반환 후 건너뜀(전체 중단 없음).
- 결과 CSV는 `utf-8-sig`(BOM) 인코딩 — Excel 호환용.
- `cache-universe`는 리밸런스 빈도 기준으로 universe 스냅샷을 캐시한다.
  분기 기준 10년 백테스트 약 40개 스냅샷. `fetch_missing=True`이므로
  첫 실행 시만 네트워크 호출 (그 후는 캐시 읽기).
