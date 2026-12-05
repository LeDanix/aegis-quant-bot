# Changelog — Aegis-Quant

Todos los cambios notables en este proyecto serán documentados en este archivo.
El formato sigue las directrices de [Keep a Changelog](https://keepachangelog.com/es-ES/1.0.0/) y se adhiere a [Semantic Versioning](https://semver.org/lang/es/).

---

## [0.9.5] — 2026-12-05

### Quantitative Backtest Audit & Causality Fixes
* **Removed 1-Day Core Idle-Capital Look-Ahead Bias (`aegis_quant/portfolio/aegis_engine.py`):**
  - Core idle capital on session `d` now strictly reflects tactical positions already open at `d-1` close, preventing the Core from anticipating same-day tactical entries.
* **Daily Mark-to-Market Accounting (`aegis_quant/portfolio/aegis_engine.py`):**
  - Open tactical positions are now marked to market daily instead of booking P&L solely at exit, exposing true Max Drawdown (`-21.11%`), Sharpe (`1.28`), and Sortino (`1.91`).
* **Total Return Benchmark & Core (`adj_close`):**
  - Updated S&P 500 Buy & Hold benchmark and Core returns to use dividend-adjusted `adj_close` (`$73,823`, `10.57%` CAGR vs `$229,852`, `17.07%` gross CAGR on Mode 3 Élite).
* **Causal M4 Trailing Stop (`aegis_quant/strategies/m4_cta_trend.py`):**
  - Evaluated `trailing_stop` using prior-session `highest_close` and `ATR(14)` before checking intraday `low`.
* **Real Core Turnover Friction Stress Test (`aegis_quant/robustness/robustness_analyzer.py`):**
  - Replaced optimistic 6 rebalances/year assumption with actual measured Core turnover (`1,395%/year`), revealing net pre-tax equity of `$61,857` (`9.59%` CAGR) at realistic 20 bps UCITS/Tradegate round-trip friction.

### Transparent Web Dashboard & Public Archive Documentation
* **Web Analysis View (`web_app/index.html`, `web_app/static/app.js`, `data/aegis_backtest_summary.json`):**
  - Updated KPI header to explicitly disclose `Capital Final Bruto 0 bps ($10k)` alongside `Neto 20 bps: $61,857 · S&P 500: $73,823`.
  - Defaulted the interactive fee simulator slider to `0.20%` (realistic European UCITS friction) and synchronized all Dual-Clock fallback metrics.
* **Public Repository README (`README.md`):**
  - Documented the audited Mode 3 Élite vs. S&P 500 Total Return comparison, friction/tax caveats, and step-by-step Linux installation & deployment instructions for public archival.

---

## [0.9.3] — 2026-11-21

### Quantitative Strategy: Motor 3 Bear Crisis Short v2
* **Fast-Crisis Backwardation Bounce Short (`aegis_quant/strategies/m3_bear_short.py`):**
  - Added fast-crisis short entries on overbought bounces below `SMA(50)` during active Backwardation (`VIX/VIX3M >= 1.00`), without waiting for a lagging Death Cross.
  - Calibrated optimal **45% short risk cap** in `MetaLabelRiskManager` (`aegis_quant/risk/meta_kelly_sizer.py`) to maximize Sharpe ratio and tactical slot balance.
  - Updated interactive M3 strategy modal (`web_app/static/motor_examples.json`) with a real 2025 `QQQ` crisis trade example.

### IBKR Gateway Resilience, Custody Safety & Tax Hardening
* **Error 326 ClientId Race Prevention (`aegis_quant/live/ibkr_adapter.py`):**
  - Added reconnection cooldown and adjacent `clientId` retry logic to eliminate Error 326 disconnects after rapid gateway restarts.
* **UCITS Custody & Cash Safety (`aegis_quant/live/ibkr_adapter.py`, `aegis_quant/tax/spanish_tax_engine.py`):**
  - Hardened UCITS custody alias resolution, `SettledCash` protection, and `SMART` order routing compliance.
  - Fixed IBKR timeout crashes and introduced weekly cold restart scheduling and watchdog outage alerts.

### Unified Versioning & Web Dashboard Synchronization
* **Single Source of Truth (`0.9.3`):**
  - Unified version `0.9.3` across `pyproject.toml`, `aegis_quant/__init__.py`, `/api/live/status` (`app_version`), `web_app/server.py`, and the web header badge (`#app-version-badge`) with cache-busted static assets (`?v=0.9.3`).
  - Added `tests/test_version_sync.py` to enforce cross-repository version consistency in CI.
* **Audited Metrics & UI Refresh (`web_app/index.html`, `web_app/static/app.js`, `data/aegis_backtest_summary.json`):**
  - Regenerated the 2007–2026 historical backtest through `2026-11-20` with Motor 3 v2 (`$638,949` gross / `$518,248` net at 5 bps, `23.29%` CAGR, `-16.28%` Max DD, `1.75` Sharpe, `873` trades).
  - Connected Dual-Clock study tables, S&P 500 reference sub-labels, and M1–M6 modal statistics dynamically to `/api/summary` with synchronized fallback values.
  - Refined matte dark mode styling, added visual refresh feedback, and clarified broker connection status indicators.

### Dependencies & Maintenance
* Updated `urllib3 >= 2.8.0`, `pytest >= 9.2.0`, and `ruff >= 0.17.5` in `pyproject.toml`.

---

## [0.9.2] — 2026-11-08

### Telegram Bot API Integration & Dual Notification Architecture
* **Direct Telegram Bot API Integration (`aegis_quant/live/multi_channel_notifier.py`):**
  - Native HTTPS dispatch with HTML message formatting support.
  - Multi-topic supergroup routing via `message_thread_id` (Topic ID `4` for `AQ Trading Bot`).
  - Independent live connection test endpoint (`/api/live/action/TEST_TELEGRAM`).
* **Interactive UI Notification Switcher (`web_app/index.html`, `web_app/static/app.js`):**
  - Accordion switcher supporting hot-swapping between Signal Messenger (CallMeBot) and Telegram Bot API.
  - Inert state persistence: unselected channel configuration is preserved in `data/bot_live_config.json` without data loss.

### Institutional Minimalist Front-End Redesign
* **Strict No-Emoji Policy:**
  - Complete removal of emojis across buttons, headers, cards, navigation tabs, and status badges.
* **Concise UI Copy:**
  - Elimination of conversational subtitles and educational paragraphs below input fields.
  - Minimalist monospace status badges (`Activo` / `Inactivo`).
* **Assistant & Visual Governance (`GEMINI.md`):**
  - Added Section 5 defining institutional aesthetic standards (Bloomberg/TWS style) and strict separation of UI and documentation.

### Documentation & Operational Guides
* **Comprehensive Update of `docs/MANUAL_DE_USO.md`:**
  - Fully updated with dual notification setup, Telegram `@BotFather` configuration, and topic threads.
  - In-depth documentation of the Daily AI Auditor (`scripts/audit_ai_daily.py` at 21:56 CET via `agy -p`).
  - Sensitive credential masking (`••••`) and anti-secrets pre-commit guard details.
  - PEP 621 packaging guidelines and reorganized `scripts/` directory structure.

### CI/CD Pipeline & Automated Release Workflows
* **GitHub Actions Workflows (`.github/workflows/`):**
  - Added `ci.yml`: Multi-version Python test matrix (3.11 & 3.12), Ruff lint/format checks, and automated repository secrets scan.
  - Added `release.yml`: Automated GitHub release publisher triggered on semantic version tags (`v*.*.*`).

---

## [0.9.1] — 2026-11-08

### 🧹 Reorganización Estructural y Limpieza de Raíz
* **Reubicación de Scripts de Utilidad:**
  - Trasladados a `scripts/`: [`scripts/main_backtest.py`](scripts/main_backtest.py), [`scripts/daily_scanner.py`](scripts/daily_scanner.py) y [`scripts/build_dashboard.py`](scripts/build_dashboard.py).
  - Inyección de resolución de rutas canónicas (`BASE_DIR`) y `sys.path.insert(0, BASE_DIR)` en todos los scripts para ejecución portable desde cualquier directorio de trabajo.
  - Actualización de exclusiones de análisis estático en `pyproject.toml` y `sonar-project.properties` para abarcar `scripts/**`.
* **Centralización de Documentación:**
  - Reubicado `ROADMAP.md` a [`docs/ROADMAP.md`](docs/ROADMAP.md) con enlaces cruzados desde `README.md`.
* **Despliegue y Windows:**
  - Archivado de plantilla systemd en [`deploy/systemd/aegis-quant.service`](deploy/systemd/aegis-quant.service).
  - Preservado el lanzador rápido para Windows [`iniciar_web.bat`](iniciar_web.bat) en la raíz con ruta relativa portable a `web_app/server.py`.
* **Eliminación de Artefactos Obsoletos:**
  - Eliminado `dashboard.html` estático (1.5 MB) del árbol Git y añadido a `.gitignore` para prevenir bloat del repositorio.

### 📦 Unificación Canónica de Dependencias (PEP 621)
* **Retirada de `requirements.txt`:**
  - Todas las dependencias principales (`requests`, `urllib3`, `ib-async`) y de desarrollo (`pytest`, `ruff`) están unificadas exclusivamente en `pyproject.toml`.
  - Declarado grupo `[project.optional-dependencies] dev` para instalación estándar con `pip install -e ".[dev]"`.
  - Actualizado el script de aprovisionamiento en servidor `deploy/install_ubuntu.sh` y guías de migración y pull requests.

### 🎨 Ajustes Ergonómicos de Interfaz Web
* Botones de acción *"Actualizar Datos"* y *"Pausar Bot"* con altura institucional (42 px) y distribución en grid equilibrada.
* Exclusividad en Motores Tácticos para operaciones vivas aceptadas y abiertas en cartera.
* Feedback de verificación unificado inmediatamente bajo los botones en la pestaña Configuración.

---

## [0.9.0] — 2026-11-07

### 🌟 Hito Mayor: Simulación Institucional Completa y Auditoría Desatendida con IA

Esta versión marca la transición formal a **Beta Institucional v0.9.0**, completando la arquitectura integral del bot cuantitativo con conexión real a Interactive Brokers (Paper Trading), supervisión diaria por IA en Signal Messenger y una interfaz web responsive de alta fidelidad.

### ✨ Añadido
* **Auditoría Diaria Inteligente Post-Cierre (`scripts/audit_ai_daily.py`):**
  - Ejecución desatendida automática a las **21:56 CET** (1 minuto tras el ciclo de mercado de las 21:55).
  - Consulta en tiempo real de telemetría, `journalctl`, libro de órdenes y custodia en IBKR.
  - Razonamiento profundo con el modelo de IA de Antigravity (`agy -p`) para emitir veredictos estructurados (🟢 PASS, 🟡 WARN, 🔴 FAIL).
  - Envío automático e instantáneo de veredictos y soluciones paso a paso a Signal Messenger.
  - Tarea en Crontab con comprobación automática de huso horario peninsular (`Europe/Madrid`), inmune a cambios de hora invierno/verano (CET/CEST).
* **Instalador de Despliegue en 1 Comando (`deploy/install_ubuntu.sh`):**
  - Despliegue automatizado en servidores Ubuntu (Docker, Python `.venv`, IB Gateway, Systemd 24/7 y Crontab).
* **Guía Completa de Migración (`docs/MIGRATION_AND_SERVER_DEPLOY.md`):**
  - Arquitectura del servidor, checklist de credenciales y procedimientos de recuperación ante desastres.
* **Módulo Fiscal Automático AEAT (IRPF / Ganancias Patrimoniales):**
  - Motor FIFO estricto con detección de la Regla de los 2 meses (pérdidas diferidas), conversión oficial de tipos de cambio del BCE y exportación para Modelo 720 / Declaración de la Renta.
* **Infraestructura de GitHub y Reglas de Desarrollo:**
  - Pipeline de CI/CD en GitHub Actions (`.github/workflows/ci.yml`) con ejecución de tests unitarios, linter `ruff` y escaneo de secretos.
  - Plantilla de Pull Request (`.github/PULL_REQUEST_TEMPLATE.md`) con lista de verificación de riesgo cuantitativo.
  - Plantillas de incidencias (`bug_report.yml`, `feature_request.yml`, `quant_hypothesis.yml`).
  - Configuración de dependencias automáticas (`.github/dependabot.yml`).

### 🛡️ Seguridad y Resiliencia
* **Enrutamiento Inteligente SMART en IBKR:**
  - Migración del enrutamiento directo (Gettex) a `SMART routing` en órdenes UCITS fuera de horario regular para erradicar el Error 10311 ("Precautionary Settings").
* **Conciliación Estricta de Custodia y Época (`env_epoch_date`):**
  - Purgado automático de señales tácticas huérfanas o previas al arranque del entorno activo.
  - Registro inmediato de órdenes rechazadas/canceladas y resguardo del 100% del capital en liquidez ante fallos de pasarela.
  - Despacho de alertas urgentes a Signal ante órdenes rechazadas por el bróker.

### 🎨 Mejoras de Interfaz Web (PC y Móvil)
* **Panel de Inicio Unificado:**
  - Botones *"Actualizar Datos"* y *"Pausar Bot"* con ancho fijo compacto idéntico a la vista móvil (`max-w-[340px]`), colocados uno al lado del otro con altura ergonómica de 42 px igualada al *Control de Emergencia*.
  - Indicadores de estado del bot, modo de ejecución y sincronización alineados institucionalmente.
* **Motores Tácticos:**
  - Visualización exclusiva de operaciones reales aceptadas y abiertas en cartera.
  - Retirada de la etiqueta de fecha global en la cabecera para evitar confusión con posiciones de fechas mixtas.
  - Expansión a ancho completo (`w-full`) en pantallas de escritorio.
* **Selector de ETFs:**
  - Eliminación de textos largos descriptivos, dejando únicamente chips limpios `[TICKER UCITS]` tanto en PC como en móvil.
* **Pestaña de Análisis:**
  - Filtros compactos por motor (`Top35`, icono de ojo tachado para ocultar marcadores, `M1` a `M6`).
  - Selectores de escala `Lin` y `Log` acompañados de iconos vectoriales representativos.
* **Configuración:**
  - Supresión de avisos duplicados en botones de prueba de conexión y verificación de contratos UCITS.

### 🧪 Calidad de Código
* Batería completa de **106 tests unitarios pasando al 100%**.
* Conformidad total con `ruff` y estándares de código limpio Python 3.11/3.12.
