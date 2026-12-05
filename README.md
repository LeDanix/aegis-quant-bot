# Aegis-Quant: Quantitative Trading Engine & Paper Trading Control Center

> **Project Status: Archived / Public Research & Engineering Showcase**
>
> **Aegis-Quant** is an open-source, white-box quantitative trading framework and 24/7 web control center built in Python. After completing an internal quantitative audit (fixing look-ahead bias, adding daily mark-to-market accounting, measuring real Core turnover, and factoring in European UCITS spreads and Spanish annual capital gains tax), we decided to **close active development and publish the repository transparently**.
>
> **Honest takeaway:** While the system significantly reduces historical max drawdown compared to S&P 500 Buy & Hold (**-21.1% vs -55.2%**), **under realistic retail execution costs (15–20 bps round-trip on European UCITS ETFs) and annual capital gains taxation (IRPF in Spain), a simple passive S&P 500 accumulating ETF/index fund outperforms this active bot over the long term.** This repository is shared as a real-world engineering reference and a case study on quantitative backtesting pitfalls.

---

## Audited Performance (2007–2026 | Initial Capital: $10,000)

All figures below come from the **corrected, strictly causal backtest engine** (`scripts/main_backtest.py`):
- **No look-ahead bias**: Core idle capital allocation on session $T$ only uses tactical positions already open at $T-1$ close, and `M4` trailing stops use prior-session `highest_close` and `ATR(14)`.
- **Daily Mark-to-Market (MTM)**: Open tactical positions are valued daily against close prices so drawdown, volatility, and Sharpe reflect real equity swings.
- **Total Return Benchmark (`adj_close`)**: Both the S&P 500 benchmark and Core allocations include reinvested dividends (matching UCITS accumulating ETFs).

### 1. Gross Strategy Comparison (0 bps friction, before taxes)

| Strategy / Mode | Final Equity | Total Return | CAGR | Max DD | Sharpe | Sortino | Calmar | Trades |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Benchmark: S&P 500 Buy & Hold (`SPY` Total Return)** | **$73,823** | **+638.2%** | **10.57%** | **-55.19%** | **0.62** | — | **0.19** | 1 |
| Mode 1: Conservative Tactical (1.5% risk, no Core) | $91,488 | +814.9% | 11.77% | -12.94% | 1.38 | — | 0.91 | — |
| Mode 2: Pure Tactical Scherman + VTS (2.5% risk, no Core) | $176,288 | +1,662.9% | 15.52% | -21.31% | 1.33 | — | 0.73 | — |
| Mode 3 Base: SPY Trend Core + 4 Tactical Engines | $197,490 | +1,874.9% | 16.18% | -18.88% | 1.34 | — | 0.86 | — |
| **Mode 3 Élite (Single-Clock 15:55 NY only)** | $194,966 | +1,849.7% | 16.10% | -20.96% | 1.18 | 1.76 | 0.77 | 840 |
| **Mode 3 Élite (Dual-Clock: 15:55 NY + Intraday Stops)** | **$229,852** | **+2,198.5%** | **17.07%** | **-21.11%** | **1.28** | **1.91** | **0.81** | **874** |

### 2. Execution Friction Stress Test (Mode 3 Élite — Real Measured Turnover)

Because the adaptive Core resizes whenever tactical slots open/close or realized volatility shifts, measured **Core annual turnover is 1,395%/year** on top of **874 tactical trades**. Accounting for actual turnover drastically changes net performance:

| Friction Scenario (Round-Trip) | Net Final Equity (Pre-Tax) | Net CAGR (Pre-Tax) | Beats S&P 500 (10.57% gross)? |
| :--- | ---: | ---: | :---: |
| 0 bps (Ideal / Frictionless Backtest) | $229,852 | 17.07% | Yes |
| 5 bps (0.05% — Institutional / US ETFs) | $165,571 | 15.16% | Yes |
| 10 bps (0.10% — Standard Broker) | $119,258 | 13.27% | Yes |
| **20 bps (0.20% — Realistic UCITS/Tradegate + Slippage)** | **$61,857** | **9.59%** | **No** |
| 35 bps (0.35% — High Stress / Wide Spreads) | $23,093 | 4.30% | No |

### 3. Additional Real-World Caveats (Why We Do Not Recommend Live Deployment)

1. **Annual Tax Drag (Spain IRPF):** A passive accumulating S&P 500 ETF (`SPYL`) defers 100% of capital gains tax until final liquidation (~**9.5% net CAGR after IRPF**). Active rotation triggers taxable events every profitable year (19%–28% IRPF) plus potential 2-month wash-sale deferrals (Art. 33.5.f LIRPF), cutting net compounding by ~2% annually.
2. **Bitcoin Hindsight Bias (`M4`):** `BTC` accounts for ~66% of Motor 4's raw cumulative return (2014–2026), even though the European ETP (`BTCE`) did not exist until June 2020 and charges a 2.00% annual TER. Excluding `BTC` reduces net after-tax CAGR well below passive S&P 500.
3. **Same-Bar Close Execution vs. `T+1` Open:** Signals are evaluated at `15:55 NY` (5 minutes before NYSE close) assuming fills near daily `Close`. Under `T+1 Open` execution, pure tactical CAGR drops by ~2.25 percentage points.
4. **Monte Carlo (1,000 block-bootstrap runs, 8% missed signals):** Probability of beating S&P 500 gross is **69.4%**, median final equity **\$96,541** (12.13% CAGR, -21.85% DD), 5th-percentile worst case **\$38,402** (7.03% CAGR, -32.73% DD).

---

## What Is Included in This Project

Even though the trading edge does not survive retail European friction + taxes, the codebase implements a complete end-to-end trading platform:

* **Quantitative Engine (`aegis_quant/`)**:
  * 6 modular OOP strategies (`M1` Pullback, `M2` VIX Divergence, `M3` Bear/Crisis Short, `M4` Multi-Asset CTA Trend, `M5` VIX/VIX3M Vol-Crush, `M6` Turn-of-the-Month Flow).
  * Volatility Term Structure (`VIX/VIX3M`) regime classifier, Volatility Targeting, and Fractional Kelly / Risk-Parity sizing.
  * Dual-Clock live scheduler (`15:55 America/New_York` Alpha clock + `15m` silent intraday stop sentinel).
* **Broker & Execution Safety (`aegis_quant/live/`)**:
  * `LocalPaperBrokerAdapter` for zero-credential local paper trading.
  * `IBKRBrokerAdapter` (`ib_async`) with strict Paper/Live account guards, UCITS EUR ISIN mapping (`SPYL`, `XNAS`, `PPFB`, `SXRC`, `OD7F`, `OD7Z`, `BTCE`, `DXS3`), dual price oracle, idempotent order manager, and custody reconciliation.
  * Multi-channel alerts (Signal CLI REST / CallMeBot / Telegram) and atomic JSON config persistence.
* **Spanish Tax Engine (`aegis_quant/tax/`)**:
  * Automated FIFO lot tracking, daily ECB EUR/USD conversion, 2-month wash-sale rule (Art. 33.5.f LIRPF), 4-year loss carryforward, and Renta WEB CSV export.
* **Web Command Center (`web_app/`)**:
  * Zero-framework Python HTTP/REST server on port `8085` with an institutional single-page dashboard (Apache ECharts 5, light/dark themes, live controls, ETF charts, and backtest analytics).

---

## Architecture & Directory Structure

```text
aegis-quant-bot/
├── aegis_quant/
│   ├── models/                 # Domain dataclasses (MarketBar, EnrichedBar, TradeSignal, ClosedTrade)
│   ├── data/                   # Yahoo Finance repository, local JSON cache & ETF chart service
│   ├── indicators/             # Causal feature engine (SMA, RSI2, Bollinger, ATR14, Realized Vol, VTS)
│   ├── strategies/             # BaseStrategy + 6 tactical engines (m1..m6)
│   ├── risk/                   # MetaLabelRiskManager (risk sizing, VTS regime, Core allocation)
│   ├── portfolio/              # AegisPortfolioEngine (causal MTM backtest & live portfolio targeter)
│   ├── robustness/             # Friction stress tests, Monte Carlo, subperiod & sensitivity checks
│   ├── tax/                    # Spanish AEAT FIFO + ECB FX + 2-month wash-sale engine
│   └── live/                   # Bot controller, Paper & IBKR adapters, order manager, alerts
├── scripts/
│   ├── main_backtest.py        # Full 2007–2026 audited backtest & summary JSON generator
│   ├── daily_scanner.py        # One-shot CLI live market scanner
│   └── build_dashboard.py      # Static audit dashboard generator
├── web_app/
│   ├── server.py               # Threaded REST API & web server (port 8085)
│   ├── index.html              # Single-page institutional dashboard
│   └── static/                 # Frontend JS/CSS assets
├── deploy/
│   ├── install_ubuntu.sh       # All-in-one Ubuntu Server 24/7 installer (venv + systemd + IB Gateway)
│   ├── docker-compose.yml      # Containerized web server & paper bot
│   └── ib-gateway/             # Optional Interactive Brokers Gateway Docker setup
├── tests/                      # Automated Pytest suite
├── docs/                       # Detailed operational manuals & audit history (Spanish)
└── pyproject.toml              # PEP 621 project metadata & dependencies
```

---

## Running on Linux (Ubuntu / Debian / Arch / Fedora)

### Prerequisites
- Linux (x86_64 or ARM64)
- **Python 3.10+** (`python3`, `python3-venv`, `python3-pip`)
- `git`
- *(Optional)* Docker & Docker Compose if you want to run containerized or connect IB Gateway

### 1. Clone and Install in a Virtual Environment

```bash
git clone https://github.com/LeDanix/aegis-quant-bot.git
cd aegis-quant-bot

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e ".[dev]"
```

### 2. Run the Audited Backtest (2007–2026)

This downloads/refreshes daily historical bars into `data/` and writes the full audited metrics to `data/aegis_backtest_summary.json`:

```bash
python scripts/main_backtest.py
```

### 3. Launch the Web Control Center (Local Paper Trading)

```bash
aegis-server
# or explicitly on port 8085:
python web_app/server.py 8085
```

Open your browser at:
- **Web Dashboard**: `http://localhost:8085`
- **Live Status API**: `http://localhost:8085/api/live/status`
- **Backtest Summary API**: `http://localhost:8085/api/summary`

### 4. Other Useful CLI Commands

```bash
# Run a one-shot daily market scan
python scripts/daily_scanner.py

# Run the automated test suite
pytest tests/

# Run linter and formatter checks
ruff check .
ruff format --check .
```

### 5. Optional: 24/7 Server Deployment on Ubuntu (systemd / Docker)

* **Docker Compose (Paper Trading Web Server)**:
  ```bash
  docker compose -f deploy/docker-compose.yml up -d
  ```
* **Ubuntu Server All-in-One Installer (`systemd` service + optional IB Gateway)**:
  ```bash
  sudo bash deploy/install_ubuntu.sh
  ```
  The systemd service runs `web_app/server.py 8085` under `aegis-quant.service` (`journalctl -u aegis-quant -f` to inspect logs).

---

## Documentation (`docs/`)

Operational guides and historical engineering notes are stored in [`docs/`](docs/) (written in Spanish):
- [MANUAL_DE_USO.md](docs/MANUAL_DE_USO.md): End-user web dashboard & Dual-Clock operational manual.
- [REQUISITOS_Y_TESTS_FIABILIDAD.md](docs/REQUISITOS_Y_TESTS_FIABILIDAD.md): Reliability and safety requirements specification.
- [OPERATIONAL_FAQ_AND_DECISIONS.md](docs/OPERATIONAL_FAQ_AND_DECISIONS.md): Historical engineering decisions and UCITS instrument mapping.
- [AUDIT_AND_PROPOSALS.md](docs/AUDIT_AND_PROPOSALS.md): Historical ablation studies and strategy proposals.

---

## Disclaimer

This software is provided **strictly for educational, research, and software engineering purposes**. Nothing in this repository constitutes financial, investment, or tax advice. Past backtested performance —even after removing look-ahead bias— does not guarantee future results. Use at your own risk.
