# KR Quant Platform

한국 주식 퀀트 백테스팅 플랫폼. pykrx로 KRX 데이터를 수집하고, Parquet 증분 캐시에 저장하며, 멀티팩터 전략으로 백테스팅합니다.

---

## 빠른 시작 — 한 줄로 전체 파이프라인

```bash
krq backtest --start 20200101 --end 20241231
```

이 명령 한 줄이 **유니버스 빌드 → 가격 캐시 → 재무 캐시 → 백테스팅 → 결과 저장**까지 전부 실행합니다.
내부적으로 `build_universe()` → `warm_prices()` → `warm_fundamentals()` → `BacktestEngine.run()`을 순차 수행합니다.

각 단계를 분리 실행하는 것은 다음과 같은 상황에 유용합니다:
- 캐시 warm-up이 일부 실패한 티커만 재시도 (`cache-prices`/`cache-fundamentals` 재실행)
- 전체 캐시를 새로 받고 싶을 때 (`--refresh`)
- 유니버스 구성만 확인 (`universe`)

---

## 설치

```bash
pip install kr-quant-platform
```

개발 모드:
```bash
pip install -e ".[dev]"
```

### 환경 변수

`.env` 파일에 KRX 로그인 정보를 설정합니다 (pykrx 세션 인증 필수). `.env`는 `.gitignore`에 포함되어 있어 커밋되지 않습니다.

```
KRX_ID=your_krx_id
KRX_PW=your_krx_password
```

**중요**: `load_dotenv()`는 pykrx import보다 **먼저** 호출되어야 합니다. pykrx의 `auth.py`가 모듈 로드 시점에 `os.getenv("KRX_ID")`를 기본 인자로 평가하기 때문입니다. `krquant/cli.py`는 이 순서를 지키고 있으니, 새 진입점을 만들 때도 동일하게 처리하세요.

---

## 설정

`config/config.yaml`에서 설정을 변경할 수 있습니다. 파일이 없으면 기본값으로 동작합니다.

```yaml
cache_dir: cache
output_dir: outputs
market: ALL               # KOSPI, KOSDAQ, ALL
universe_size: 600
top_n: 30
rebalance: quarterly
fee_bps: 15.0
slippage_bps: 10.0
factor_weights:
  momentum: 0.25
  short_term_reversal: 0.15
  value: 0.25
  quality: 0.20
  low_volatility: 0.20
risk:
  max_position_weight: 0.10
  market_timing:
    enabled: false        # 200일 이동평균선 필터 사용 여부
    ma_window: 200
  fundamental_lag_days: 60   # 재무 데이터 발표 지연 (일), 60 = 2개월 lag
```

> `pyproject.toml` 및 `config.py`(pydantic `AppConfig`)가 유일한 정확한 스키마입니다.

---

## CLI 명령어 상세

모든 명령은 **저장소 루트**에서 실행하세요 (`config/config.yaml` 상대 경로 때문).  
진입점: `krq`

---

### `krq universe` — 유니버스 조회

**전체 옵션:** `--date` `--market`(기본 ALL) `--limit`(기본 600) `--config`

```bash
krq universe --date 20240131 --market ALL --limit 600
```

**내부 로직:**

1. 캐시 파일 `cache/universe/{date}_{market}_{limit}.parquet`가 이미 있으면 즉시 반환
2. 없으면 `PyKrxSource.market_cap()` 호출 (네트워크)
   - `market=ALL`: KOSPI + KOSDAQ 각각 `get_market_cap_by_ticker()` 호출 후 `pd.concat`
3. 시가총액 기준 내림차순 정렬 → `limit`개 선택 → Parquet 저장
4. 결과 출력 (상위 20개)

**실패 시:** 유니버스가 비어 있으면 `[yellow]universe is empty[/yellow]` → `typer.Exit(code=1)`로 종료.

---

### `krq cache-prices` — OHLCV 캐시

**전체 옵션:** `--start` `--end` `--market`(ALL) `--limit`(600) `--universe-date`(기본=end) `--refresh` `--config`

```bash
# 증분 캐시 (기존 데이터 보존, 앞/뒤 gap만 채움)
krq cache-prices --start 20200101 --end 20241231

# 전체 재수집
krq cache-prices --start 20200101 --end 20241231 --refresh
```

**내부 로직:**

1. `build_universe()` → 유니버스 조회 (비어 있으면 종료)
2. 각 티커에 대해 `get_prices()` 호출:
   - `_read()`: 기존 parquet 읽기 (없으면 빈 DataFrame)
   - `_missing_ranges()`: 요청 범위 대비 앞/뒤 gap 계산
   - pykrx API로 gap만 fetch → `pd.concat` 후 `_write()`로 저장
   - `refresh=True`면 기존 캐시 무시, 전 기간 재다운로드
3. tqdm progress bar 표시, 개별 티커 실패는 건너뜀
4. 완료 후 통계 출력

**주의:** pykrx 호출마다 0.15초 sleep. 600종목 warm-up은 수분 소요.

---

### `krq cache-fundamentals` — 재무 데이터 캐시

**전체 옵션:** `--start` `--end` `--market`(ALL) `--limit`(600) `--universe-date`(기본=end) `--refresh` `--config`

```bash
krq cache-fundamentals --start 20200101 --end 20241231
```

cache-prices와 동일한 증분 캐시 로직. `cache/fundamentals/{ticker}.parquet`에 저장.

**컬럼:** `bps`, `per`, `pbr`, `eps`, `div`, `dps`

---

### `krq backtest` — 백테스팅 (원샷 파이프라인)

**전체 옵션:** `--start` `--end` `--market`(ALL) `--universe-size`(600) `--top-n`(30) `--initial-cash`(10,000,000) `--universe-date`(기본=start) `--config`

```bash
krq backtest --start 20200101 --end 20241231 --top-n 30 --initial-cash 100000000
```

**내부 로직(전체 파이프라인):**

1. `build_universe()` → 유니버스 빌드 (비어 있으면 종료)
2. `warm_prices()` → 가격 데이터 캐시 (증분, 네트워크)
3. `warm_fundamentals()` → 재무 데이터 캐시 (증분, 네트워크)
4. `BacktestEngine.run(tickers, start, end)`:
   - `_build_calendar()`: 첫 20개 티커 중 캐시가 있는 첫 번째 티커의 거래일을 전체 달력으로 사용
   - `_load_price_panels()`: **모든 티커 price+ohlcv를 `ThreadPoolExecutor(max_workers=8)`로 병렬 Parquet 읽기** (`fetch_missing=False` — 네트워크 미호출)
   - `_load_fundamentals_panel()`: 같은 방식으로 재무 데이터 병렬 로드
   - 일별 equity tracking (price_panel에서 종가 조회)
   - 월 마지막 거래일 리밸런스: `MultifactorStrategy.target_weights()` 호출
   - sell → buy 순서 체결, `abs(diff) < 10,000` 소액 거래 생략
5. 결과 저장 (`outputs/bt_{start}_{end}/`)
6. 요약 테이블 출력 (CAGR, MDD, Sharpe 등)

**캐시가 전혀 없으면?** `RuntimeError("No price calendar found...")` — 먼저 `cache-prices`/`cache-fundamentals`를 실행해야 합니다.

**백테스트는 네트워크를 사용하지 않습니다.** `fetch_missing=False`로 설정되어 오직 Parquet 캐시만 읽습니다.

---

### `krq show-summary` — 결과 확인

```bash
krq show-summary outputs/bt_20200101_20241231/summary.csv
```

저장된 백테스트 요약 CSV를 읽어 출력합니다. 단순한 csv 출력기입니다.

---

## 출력 파일

`outputs/bt_{start}_{end}/` 디렉토리에 저장:

| 파일 | 내용 |
|------|------|
| `equity_curve.csv` | 일별 포트폴리오 가치 |
| `trades.csv` | 거래 내역 (date, ticker, side, price, qty, amount, fee_slippage) |
| `summary.csv` | 성과 지표 요약 |

모든 CSV는 `utf-8-sig`(BOM) 인코딩 — Excel에서 직접 열람 가능.

---

## 아키텍처

```
┌─────────────────────────────────────────────┐
│              CLI (typer)                     │
│  krq universe / cache-prices / backtest ...  │
└──────────────────┬──────────────────────────┘
                   │
┌──────────────────▼──────────────────────────┐
│             config.py                        │
│  AppConfig (pydantic) ← config/config.yaml   │
└──────────────────┬──────────────────────────┘
                   │
┌──────────────────▼──────────────────────────┐
│           data 계층                          │
│                                              │
│  PyKrxSource  ──→  pykrx API                 │
│       │            (get_market_ohlcv_by_date)│
│       │            (get_market_fundamental)  │
│       ▼                                      │
│  ParquetCache ──→ cache/{prices,fundamentals,universe}/*.parquet
│       │                                      │
│       ▼                                      │
│  BacktestEngine  ←  3-panel pre-load         │
└──────────────────┬──────────────────────────┘
                   │
┌──────────────────▼──────────────────────────┐
│         strategy 계층                        │
│                                              │
│  MultifactorStrategy                         │
│       │   target_weights()                   │
│       │   rank()                             │
│       ▼                                      │
│  factors/multifactor.py                      │
│    price_momentum, short_term_reversal,      │
│    value_score, quality_proxy, low_volatility│
│  factors/core.py                             │
│    zscore, winsorize                         │
└──────────────────┬──────────────────────────┘
                   │
┌──────────────────▼──────────────────────────┐
│         backtest 계층                        │
│                                              │
│  BacktestEngine.run()                        │
│    ─ _load_price_panels()  (ThreadPool, 8)  │
│    ─ _load_fundamentals_panel() (ThreadPool) │
│    ─ 달력 loop                               │
│    ─ 월별 리밸런스                            │
│  BacktestResult.save()                       │
│  metrics.perf_stats()                        │
└──────────────────────────────────────────────┘
```

### 데이터 흐름

```
pykrx API (0.15s sleep/call)
   │
   ▼
PyKrxSource (try/except wrapper, 한글→영문 컬럼 변환)
   │
   ▼
ParquetCache (증분 캐시: 앞/뒤 gap만 채움)
   │
   ▼
BacktestEngine.run() — 3-panel pre-load (1회, fetch_missing=False)
   ├── price_panel  (DataFrame: date × ticker, close)
   ├── ohlcv_panel  (dict[ticker] → OHLCV DataFrame)
   └── fund_panel   (dict[ticker] → fundamentals DataFrame)
       │
       ▼
   rebalance day마다 MultifactorStrategy.target_weights()
       │
       ▼
   rank() → 각 티커 5개 팩터 계산
       │
       ▼
   score_cross_section() → winsorize → z-score → weighted sum → top_n → equal-weight
```

---

## 캐시 구조

```
cache/
├── prices/{ticker}.parquet        # OHLCV (open, high, low, close, volume, trading_value)
├── fundamentals/{ticker}.parquet  # 재무 (bps, per, pbr, eps, div, dps)
└── universe/{date}_{market}_{limit}.parquet
```

### 증분 캐시 알고리즘 (`_missing_ranges`)

```
cached:     [-----기존 데이터-----]
requested:  [=======요청 범위=======]
missing:        ^앞쪽^         ^뒤쪽^
→ 앞쪽 gap: (start, cached_min - 1)
→ 뒤쪽 gap: (cached_max + 1, end)
```

- 캐시가 비어 있으면 전체 범위가 missing
- **중간 hole은 탐지하지 않음** (pykrx가 연속 데이터를 반환하므로 현실적으로 발생하지 않음)
- `refresh=True`면 기존 캐시 무시, 전 기간 재다운로드
- `fetch_missing=False`면 캐시만 읽고 네트워크 호출 없음 — 백테스트 엔진이 이 모드로 동작
- `_read()`: Parquet 파일 없으면 빈 DataFrame 반환 (예외 없음)

---

## 상세 로직

### 1. PyKrxSource (`krquant/data/pykrx_source.py`)

pykrx API 어댑터. 모든 public 메서드가 `try/except`로 감싸져 있어 부분 장애에 강건.

| 메서드 | pykrx 함수 | 반환 |
|--------|-----------|------|
| `tickers(date, market)` | `get_market_ticker_list` | `list[str]` (ALL: KOSPI∪KOSDAQ 정렬) |
| `name(ticker)` | `get_market_ticker_name` | `str` (실패 시 ticker 자체 반환) |
| `market_cap(date, market)` | `get_market_cap_by_ticker` | `DataFrame` (ticker, market_cap, trading_value) |
| `ohlcv(ticker, start, end)` | `get_market_ohlcv_by_date` | `DataFrame` (open, high, low, close, volume, trading_value) |
| `fundamentals(ticker, start, end)` | `get_market_fundamental_by_date` | `DataFrame` (bps, per, pbr, eps, div, dps) |

**핵심:**
- 한글 컬럼명 → 영문 소문자 변환
- 각 호출 후 `polite_sleep(0.15)`으로 rate-limit 방지
- 실패 시 `logger.warning()` + 빈 DataFrame → 상위에서 graceful 처리
- `fundamentals()` 빈 데이터: `logger.debug("no fundamentals for ...")`

### 2. MultifactorStrategy (`krquant/strategy/multifactor.py`)

**`rank(tickers, asof, lookback_start, ohlcv_panel?, fund_panel?, fund_asof?)`:**

각 티커 순회하며 5개 팩터 계산:

```
1. ohlcv_panel 우선 사용, 없으면 cache.get_prices() fallback
2. fund_panel 우선 사용, 없으면 cache.get_fundamentals() fallback
3. 5개 팩터 계산:
   - price_momentum(prices["close"])       — 252일 수익률 (최근 21일 스킵)
   - short_term_reversal(prices["close"])  — 21일 수익률의 음수
   - value_score(fundamentals)             — (1/PER + 1/PBR + div/100) / N
   - quality_proxy(fundamentals)           — EPS/BPS (ROE proxy)
   - low_volatility(prices["close"])       — 126일 변동성의 음수
4. score_cross_section(): winsorize(5~95%) → z-score → 가중합 → score 내림차순
```

**`target_weights()`:** 상위 `top_n` 선택, 역변동성 가중(inverse-vol) + `max_position_weight` cap 적용.

### 3. 팩터 함수 (`krquant/factors/multifactor.py`)

| 팩터 | 함수 | 설명 |
|------|------|------|
| 모멘텀 | `price_momentum(close, 252, 21)` | 252일 수익률, 최근 21일 스킵 |
| 단기 리버설 | `short_term_reversal(close, 21)` | 21일 수익률의 음수 |
| 가치 | `value_score(fund_df)` | (1/PER + 1/PBR + div/100) / N |
| 퀄리티 | `quality_proxy(fund_df)` | EPS/BPS (ROE proxy, BPS≤0이면 NaN) |
| 저변동 | `low_volatility(close, 126)` | 126일 일별수익률 표준편차의 음수 |

`zscore()`, `winsorize()`는 `krquant/factors/core.py`에 있음.

**빈 데이터 처리:**
- 모든 팩터 함수: 데이터 부족 시 `float("nan")` 반환
- `score_cross_section`: nan은 0으로 채워서 합산
- 데이터가 전혀 없는 티커는 rank 결과에서 제외

### 4. 성과 지표 (`krquant/backtest/metrics.py`)

| 지표 | 계산식 |
|------|--------|
| total_return | `equity[-1] / equity[0] - 1` |
| CAGR | `(equity[-1] / equity[0]) ^ (1/years) - 1` |
| MDD | `min(equity / cummax - 1)` |
| 연 변동성 | `ret.std() * sqrt(252)` |
| Sharpe | `(ret.mean() * 252) / vol` |

---

## 에러 처리 전략

모든 pykrx API 호출은 `try/except`로 감싸져 있어 부분 장애에 강건:

- **티커 레벨 실패**: `warm_prices()`/`warm_fundamentals()`에서 개별 티커 실패는 건너뜀 (전체 진행)
- **API 일시적 장애**: pykrx의 `@dataframe_empty_handler`가 빈 DataFrame 반환
- **빈 유니버스**: `typer.Exit(code=1)`로 CLI 종료, "universe is empty" 메시지
- **캐시 없는 티커**: `cache._path().exists()`로 사전 확인 → API 재호출 방지
- **달력 없음**: `RuntimeError("No price calendar found. Run cache-prices first or check date range.")`
- **백테스트 중**: 부족한 데이터 티커는 rank에서 자동 제외

---

## 개발 명령

```bash
pip install -e ".[dev]"                           # 설치
ruff check krquant/                               # 린트 (line-length 100, py311)
pytest                                            # 전체 테스트
pytest tests/test_factors.py::test_price_momentum_returns_number  # 단일 테스트
```

- 테스트는 자격증명 없이 동작 (팩터 수학만 검증)
- CI/pre-commit/릴리스 워크플로우 없음
- 브랜치: `master`
