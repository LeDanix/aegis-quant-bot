# Aegis-Quant: Institutional Quantitative Trading Framework (OOP)

**Aegis-Quant** is an institutional-grade, white-box quantitative portfolio engine built with strict Object-Oriented Programming (OOP) design patterns. It integrates mean-reversion and cross-asset momentum principles with apex quantitative techniques: **Volatility Term Structure (VTS VIX/VIX3M) regime filtering**, **Target Volatility sizing**, **Cross-Asset Dual Momentum**, and **Meta-Labeling with Fractional Kelly risk management**.

The flagship configuration is **Mode 3 Élite (Dual-Clock Architecture)**, an ensemble of 6 complementary tactical engines (`M1`–`M6`) plus adaptive Dual-Momentum Core and silent intraday ATR stop protection (audited 2007–2026 on `$10,000` initial capital: **`$638,949` gross / `$518,248` net at 5 bps**, **CAGR 23.29%** vs S&P 500 **8.31%**, **Max DD -16.28%** vs **-56.47%**, **Sharpe 1.75**, **Sortino 3.54**, **Calmar 1.43**, **873 trades**).

---

## Architecture & Directory Structure

```text
aegis-quant/
├── aegis_quant/
│   ├── models/
│   │   └── market_models.py        # Domain entities: MarketBar, EnrichedBar, TradeSignal, ClosedTrade (with stop_price)
│   ├── data/
│   │   ├── market_repository.py    # MarketDataRepository: Cache & Yahoo Finance ingestion (SPY, QQQ, GLD, TLT, USO, ZS, BTC)
│   │   └── etf_chart_service.py    # Isolated OHLCV & hourly chart service for the 7 operational ETFs
│   ├── indicators/
│   │   └── quant_feature_engine.py # QuantFeatureEngine: RSI(2), Bollinger Bands, ATR(14), Realized Vol, VTS Ratio
│   ├── strategies/                 # Polymorphic BaseStrategy hierarchy & 6 Quantitative Engines (m1..m6)
│   │   ├── base.py                 # BaseStrategy contract (intraday_stops Dual-Clock support & stop_price tracking)
│   │   ├── m1_pullback.py          # M1: Pullback Mean-Reversion Extreme
│   │   ├── m2_vix_divergence.py    # M2: VIX Term Structure Divergence
│   │   ├── m3_bear_short.py        # M3: Bear Crisis Short (-1x inverse UCITS)
│   │   ├── m4_cta_trend.py         # M4: Cross-Asset CTA Trend Follower (GLD, TLT, USO, ZS, BTC 15% cap)
│   │   ├── m5_vol_crush.py         # M5: Post-Panic Volatility Crush
│   │   └── m6_totm_flow.py         # M6: Turn-of-the-Month Institutional Liquidity Flow
│   ├── risk/
│   │   └── meta_kelly_sizer.py     # MetaLabelRiskManager: Risk-parity stop sizing, VTS Regime, Vol Targeting
│   ├── portfolio/
│   │   └── aegis_engine.py         # AegisPortfolioEngine: Dual-Clock simulation, margin checks & live scanning
│   ├── tax/
│   │   └── spanish_tax_engine.py   # SpanishTaxAuditor: AEAT FIFO, ECB FX, 2-month wash-sale rule & Modelo 720
│   ├── live/
│   │   ├── broker_adapter.py       # LocalPaperBrokerAdapter (in-memory persistent paper execution)
│   │   ├── ibkr_adapter.py         # IBKRBrokerAdapter (IB Gateway Docker :4002 Paper & :4001 Live · UCITS EUR)
│   │   ├── notifier_service.py     # SignalRestNotifier: CallMeBot / Signal REST alerts & closed-trade P&L summaries
│   │   ├── config_store.py         # Thread-safe atomic persistent configuration store (data/bot_live_config.json)
│   │   └── bot_controller.py       # LiveBotController: Dual-Clock runner (15:55 NY Alpha + 15m Intraday Stop Sentinel)
│   └── robustness/
│       └── robustness_analyzer.py  # Monte Carlo (1,000 runs), Execution Friction stress tests & subperiod validation
├── web_app/
│   ├── server.py                   # High-performance REST API & web dashboard backend (port 8085)
│   ├── index.html                  # Minimalist institutional single-page frontend (White & Emerald / Matte Dark)
│   └── static/
│       └── app.js                  # Apache ECharts 5, Dual-Clock comparative curves, interactive strategy modals
├── data/                           # Backtest summary JSON, historical price caches, and bot live states
├── pyproject.toml                  # Standard Poetry configuration & dependency specification
├── poetry.lock                     # Locked dependency tree
└── README.md                       # Institutional technical documentation
```

---

## Getting Started with Poetry

### Prerequisites
- Python 3.10 or higher
- [Poetry](https://python-poetry.org/) installed (`pip install poetry` or `winget install Python.Poetry`)

### 1. Installation
Install project dependencies in a self-contained virtual environment:
```powershell
poetry install
```

### 2. Run the Web Command Center
Launch the integrated web server and REST control plane:
```powershell
poetry run aegis-server
```
Navigate to:
- **Web UI**: `http://localhost:8085` (or via private LAN / Tailscale VPN on mobile devices)
- **Live Status API**: `http://localhost:8085/api/live/status`
- **Quantitative Summary API**: `http://localhost:8085/api/summary`

### 3. CLI Scripts

- **Run Historical Backtest (2007–2026)**:
  ```powershell
  poetry run python scripts/main_backtest.py
  ```

- **Run Daily Live Market Scan**:
  ```powershell
  poetry run python scripts/daily_scanner.py
  ```

- **Regenerate Static Audit Dashboard**:
  ```powershell
  poetry run python scripts/build_dashboard.py
  ```

---

## Tactical Engine Roster (Mode 3 Élite)

1. **M1 Pullback Extreme**: Mean-reversion buyer on index panics ($RSI(2) < 10$, close below lower Bollinger band).
2. **M2 VIX Term Structure Divergence**: Counter-trend long on capitulation when VIX spikes while price forms a higher low.
3. **M3 Bear Crisis Short**: Hedging engine taking tactical short exposure when the market enters high-volatility backwardation ($VIX/VIX3M > 1.0$).
4. **M4 CTA Trend Follower**: Cross-asset trend rider investing in top-momentum defensive assets (GLD, TLT, commodities) during equities distress.
5. **M5 Volatility Crush**: Rapid mean-reversion engine capitalizing on acute implied volatility collapse following systemic panic events.
6. **M6 TOTM Flow (Turn-of-the-Month)**: Institutional liquidity harvester capturing end-of-month and beginning-of-month pension/payroll rebalancing flows under Contango regime.

### Algorithmic Decision Tree & Cash Hierarchy (15:55 NY / 21:55 CET)

```mermaid
flowchart TD
    Start["⏰ 15:55 NY / 21:55 CET: Daily Alpha Scan"] --> Exits["1. Active Exit Check<br/>(Stop Loss ATR, Targets, or Time Stops)"]

    Exits -->|Yes| ClosePos["Execute exits & release capital to Cash"]
    Exits -->|No| MacroCheck
    ClosePos --> MacroCheck["2. Macro Regime Filter: VTS Curve (VIX / VIX3M)"]

    MacroCheck -->|VTS >= 1.00: Backwardation| PanicRoute["⚠️ Institutional Panic / Inverted Curve"]
    MacroCheck -->|VTS < 1.00: Contango| NormalRoute["✅ Normal / Healthy Regime"]

    %% PANIC ROUTE
    PanicRoute --> CheckM5{"VTS compression post-spike >= 1.00<br/>with RSI(2) < 45 and price floor?"}
    CheckM5 -->|Yes| M5["⚡ MOTOR 5: Vol-Crush (LONG SPY/QQQ)<br/>Captures dealer gamma/vanna unwinding"]
    CheckM5 -->|No| BunkerCash["🛑 0% Passive Equities (Bunker Mode)<br/>👉 100% of Capital in Preserved Cash"]

    %% NORMAL ROUTE: TACTICAL ENGINES
    NormalRoute --> EvalTactical["3. Tactical Evaluation M1-M6 (Priority #1)"]

    EvalTactical --> M1Check{"M1: Close > SMA200<br/>and RSI(2) < 10?"}
    M1Check -->|Yes| M1["🎯 MOTOR 1: Pullback (LONG SPY/QQQ)<br/>Mean reversion on oversold equity"]

    EvalTactical --> M2Check{"M2: RSI(2) < 20 and VIX<br/>rolling over post-spike >= 20?"}
    M2Check -->|Yes| M2["📊 MOTOR 2: VIX Divergence (LONG SPY/QQQ)<br/>Put-protection exhaustion"]

    EvalTactical --> M3Check{"M3: Close < SMA200 and<br/>overbought bear bounce?"}
    M3Check -->|Yes| M3["📉 MOTOR 3: Bear Short (SHORT SPY/QQQ)<br/>Crisis Alpha"]

    EvalTactical --> M4Check{"M4: 20-day Donchian Breakout<br/>with SMA50 > SMA200?"}
    M4Check -->|Yes| M4["⛏️ MOTOR 4: CTA Trend (LONG GLD/USO/ZS/TLT)<br/>Cross-asset trend following"]

    EvalTactical --> M6Check{"M6: Month-End T-1..T+4<br/>with RSI(2) < 35?"}
    M6Check -->|Yes| M6["📆 MOTOR 6: TOTM Flow (LONG SPY/QQQ)<br/>Institutional payroll & pension flow"]

    %% SLOTS & RISK SIZING
    M1 & M2 & M3 & M4 & M5 & M6 --> SlotCheck{"Free slot (< 3 trades)<br/>and Available Cash >= 15%?"}
    SlotCheck -->|Yes| SizeKelly["Size via Meta-Kelly Parity (15% to 55% per asset)"]
    SlotCheck -->|No| RejectTrade["Reject signal (Overleveraging prevention)"]

    SizeKelly --> OccupiedCap["Active Tactical Tranches Allocated"]
    RejectTrade --> CalcIdle
    M1Check & M2Check & M3Check & M4Check & M6Check -->|Conditions not met| CalcIdle
    OccupiedCap --> CalcIdle["4. Calculate Idle Remaining Capital<br/>(100% - Tactical Tranches)"]

    %% CORE MODE 3 & CASH SIZING
    CalcIdle --> CheckIdleCap{"Idle Capital Remaining >= 2%?"}
    CheckIdleCap -->|No| FullTactical["Portfolio 100% full of Tactical Trades<br/>👉 CASH: 0%"]
    CheckIdleCap -->|Yes| CoreRegime["5. Adaptive Core Mode 3 Allocation on Idle Capital"]

    CoreRegime --> RegSwitch{"Macro Evaluation of SPY & VIX"}

    RegSwitch -->|SPY > SMA50 & VIX < 21| CoreBull["🟢 Quiet Bull Regime:<br/>100% of idle capital to SPY (55-85%) and QQQ (15-45%)<br/>👉 CASH: 0%"]
    RegSwitch -->|SPY > SMA50 & VIX 21-24| CoreMod["🟡 Moderate Bull Regime:<br/>50% of idle capital to SPY<br/>👉 CASH: 50% of idle capital in Cash"]
    RegSwitch -->|SPY < SMA50: Defensive| CoreDef["🟠 Defensive Regime:<br/>0% in Passive Equities (up to 30% Gold if trending)<br/>👉 CASH: 70% to 100% of idle capital in Cash"]
    RegSwitch -->|VTS >= 1.00: Panic| CoreCrisis["🔴 Crisis / Backwardation Regime:<br/>0% in Passive Equities<br/>👉 CASH: 100% in Preserved Cash"]

    CoreBull & CoreMod & CoreDef & CoreCrisis & FullTactical & BunkerCash --> FinalBalance["💼 Total Portfolio = Tactical + Core + Cash = 100%"]
```

---

## Dual-Clock Execution Architecture ("Doble Contador")

Aegis-Quant separates **Alpha Generation** from **Intraday Tail-Risk Defense** via two synchronized autonomous clocks inside `LiveBotController`:

1. **Clock 1 — Primary Alpha & Core Rebalance (`15:55 America/New_York` / `21:55 Madrid`, 1x/day)**:
   - Exclusive window authorized to **open new tactical entries (`M1`–`M6`)**, execute **consolidated profit-taking exits** (`Close > SMA(5)`, `RSI(2) > 75`), and rebalance **Core Mode 3 Élite**.
   - Executes during peak global liquidity (*NYSE Closing Auction* / *Tradegate US overlap*), capturing the institutional **Overnight Drift** (where 85.5% of extreme `RSI(2) < 10` mean-reversion alpha accrues on Night 1) while avoiding midday noise and wash-sale tax friction.
2. **Clock 2 — Silent Intraday Stop Sentinel (`Every 15 minutes`, `09:45–15:40 America/New_York`)**:
   - Runs silently in the background on active NYSE sessions (deliberately skipping the noisy `09:30–09:44 NY` opening auction).
   - **Never opens entries and never cuts winning trades early**: exclusively monitors active tactical `stop_price` levels (`ATR` stops on `M1/M2/M3/M5/M6` and dynamic Donchian/`3xATR` trailing stops on `M4`).
   - When positions are safe, it performs zero orders and emits zero notification spam. If an acute intraday sell-off breaches a tactical stop, it immediately closes **only the tactical tranche** (preserving any shared Core allocation), dispatches a `🔴 OPERACIÓN CERRADA` summary to Signal, and activates a same-day anti-whipsaw cooldown at `15:55 NY`.
   - **Audited Impact (2007–2026)**: Improves Sharpe Ratio from **1.39 to 1.75 (+26%)**, reduces Max Drawdown from **-16.94% to -16.28%**, and increases net compounded equity (5 bps IBKR friction) from **$481,644 to $518,248**.

---

## Live Operations & Notifications

- **Local Paper Trading (`LocalPaperBrokerAdapter`)**: Runs real-time paper execution without requiring third-party credentials. Simulates order execution, slippage, partial tactical tranche exits, and portfolio valuation.
- **Signal Mobile Alerts**: Native integration with CallMeBot Signal Gateway or self-hosted Signal CLI REST API. Delivers daily regime states, entry/exit orders, `🟢/🔴` realized P&L trade summaries, and emergency drawdown notifications directly to your phone.
- **Interactive Web Interface**: Minimalist institutional design displaying active portfolio allocations, live Sentinel stop telemetry, comparative Dual-Clock vs Single-Clock equity curves, and stress-test diagnostics.
- **Automated Spanish Tax Engine (AEAT / IRPF)**: Built-in FIFO lot tracking, official daily ECB EUR/USD exchange rates, 2-month wash sale rule detection (Art. 33.5.f LIRPF), 4-year loss carryforward, and direct Renta WEB Box 0326–0335 CSV export.

---

## Technical & Operational Documentation (`docs/`)

All exhaustive architectural, operational, and regulatory documentation is centralized in [`docs/`](docs/):

- **[MANUAL_DE_USO.md](docs/MANUAL_DE_USO.md)**: Manual oficial exhaustivo de la plataforma web/móvil (Inicio, Cartera, ETFs, Análisis, Sistema y Configuración), arquitectura de Doble Contador (`15:55 NY` + Centinela `15m`), operativa en Euros en Tradegate y auditoría fiscal.
- **[REQUISITOS_Y_TESTS_FIABILIDAD.md](docs/REQUISITOS_Y_TESTS_FIABILIDAD.md)**: Especificación formal de los 13 requisitos de fiabilidad operativa y UX (hot-swapping de motores, botón de pánico, persistencia atómica, cortafuegos de dos niveles, modo copiloto y Centinela Intradía de Doble Contador), verificados por la suite de tests automatizados.
- **[OPERATIONAL_FAQ_AND_DECISIONS.md](docs/OPERATIONAL_FAQ_AND_DECISIONS.md)**: Registro histórico y vivo de decisiones cuantitativas, estudio empírico 2007–2026 del Doble Contador, operativa en Tradegate en EUR con órdenes Limit y selección de ETFs UCITS (`SPYL`, `EQQQ`, `4GLD`, `BTCE`, etc.).
- **[AUDIT_AND_PROPOSALS.md](docs/AUDIT_AND_PROPOSALS.md)**: Auditoría cuantitativa independiente 2007–2026, pruebas de ablación (*leave-one-out*), evaluación empírica de candidatos M6–M9 y dictamen de robustez.
- **[ROADMAP.md](docs/ROADMAP.md)**: Hoja de ruta estratégica de versiones (v0.9.3 Beta Paper -> v0.9.5 Validación en Sombra -> v1.0.0 Dinero Real en Producción).
- **[ROADMAP_AND_HANDOVER.md](docs/ROADMAP_AND_HANDOVER.md)**: Manual de traspaso técnico, fórmulas matemáticas, gestión de liquidez y protocolo de paso a dinero real.
