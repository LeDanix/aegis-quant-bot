"""
Controlador Central Orientado a Objetos del Bot de Trading (aegis_quant/live/bot_controller.py).

Funcionalidades Principales:
1. Programador Horario Inteligente (Timezone & DST Aware):
   - Anclado a las 15:55 America/New_York (5 minutos antes del cierre de Wall Street).
   - Ajusta dinámicamente la hora local de Madrid (21:55 CEST en verano / 20:55 CET en desfases DST).
2. Monitor de Pulso de Mercado en Vivo (Market Pulse):
   - Descarga cotizaciones y variaciones del día (% cambio) para SPY, QQQ, VIX, VIX3M, etc.
   - Actualiza precios reales en caliente para el cálculo de valoraciones y órdenes de bróker.
3. Notificaciones Enriquecidas para Signal y Telegram:
   - Resumen ejecutivo con variación diaria del mercado, estado de la cartera y posiciones.
   - Eliminación de artefactos de redondeo de punto flotante.
4. Orquestador de Operativa (AUTO_100 y COPILOTO):
   - Ejecución directa en bróker o creación de propuestas de confirmación.
"""

import html
import json
import os
import threading
import time
import urllib.request
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from aegis_quant import __version__
from aegis_quant.data.market_repository import MarketDataRepository
from aegis_quant.indicators.quant_feature_engine import QuantFeatureEngine
from aegis_quant.live.alert_formatters import (
    _format_currency_signal,
    build_closed_trade_notification,
    format_orders_section,
    format_positions_section,
    format_pulse_section,
)
from aegis_quant.live.broker_adapter import (
    BaseBrokerAdapter,
    LocalPaperBrokerAdapter,
)
from aegis_quant.live.config_store import BotConfigStore
from aegis_quant.live.ibkr_adapter import REVERSE_CUSTODY_TO_INTERNAL, IBKRBrokerAdapter
from aegis_quant.live.notifier_service import MultiChannelNotifier
from aegis_quant.live.nyse_calendar import (
    get_market_session_status,
    get_time_info,
    is_market_open_now,
    is_sentinel_window_now,
)
from aegis_quant.live.order_manager import IdempotentOrderManager
from aegis_quant.live.reconciliation_service import StateReconciliationService
from aegis_quant.models.market_models import MarketBar
from aegis_quant.portfolio.aegis_engine import AegisPortfolioEngine
from aegis_quant.tax.spanish_tax_engine import ECBExchangeRateProvider


class LiveBotController:
    """Controlador Central del Bot de Paper Trading 24/7 y Centro de Mando Web/Móvil."""

    def __init__(
        self,
        base_dir: str,
        summary_data: dict[str, Any],
        start_scheduler: bool = True,
        enable_network_init: bool = True,
    ):
        """
        Inicializa el controlador, almacén de configuración y programador en segundo plano.

        :param base_dir: Directorio raíz del proyecto aegis-quant-bot.
        :param summary_data: Diccionario con datos de auditoría histórica y escáner base.
        :param start_scheduler: Si True, inicia el hilo demonio horario 24/7.
        :param enable_network_init: Si True, refresca cotizaciones de mercado al arrancar.
        """
        self.base_dir = base_dir
        self.summary_data = summary_data
        self.store = BotConfigStore(base_dir)
        self.repo = MarketDataRepository(data_dir=os.path.join(base_dir, "data"))
        self.order_manager = IdempotentOrderManager()
        self._scan_lock = threading.RLock()
        self._last_auto_run_date = ""
        self._last_sentinel_slot = ""
        self._pulse_consecutive_failures = 0
        self._ibkr_last_health_check: float = time.time()
        self._ibkr_down_since: float | None = None
        self._ibkr_last_down_alert: float = 0.0
        self._ibkr_down_alerted: bool = False

        # Precios de mercado actuales y estado dinámico de motores tácticos M1-M5
        self.latest_prices: dict[str, float] = {}
        self.market_pulse_cache: dict[str, Any] = {}
        self.live_scan_cache: dict[str, Any] = dict(summary_data.get("live_scan", {}))
        self.tactical_status_cache: dict[str, Any] = {}
        self._last_pulse_time: float = time.time() if enable_network_init else 0.0
        self._pulse_lock = threading.Lock()

        for asset in self.live_scan_cache.get("assets", []):
            self.latest_prices[asset["symbol"]] = float(asset["close"])

        # Intentar refresco inicial de mercado y evaluación táctica actualizada
        if enable_network_init:
            self.refresh_market_pulse()
        try:
            self._evaluate_live_engine(refresh_remote=enable_network_init)
        except Exception as exc:
            self.store.append_log(f"Aviso en precarga táctica inicial: {exc}", "WARN")

        # Arrancar hilo vigilante del reloj horario en segundo plano (Daemon)
        if start_scheduler:
            self._scheduler_thread = threading.Thread(target=self._scheduler_loop, daemon=True)
            self._scheduler_thread.start()

        # Si la cuenta Paper está recién creada y el bot viene en AUTO_100, sincronizar cartera inicial
        state = self.store.get_state()
        if enable_network_init and not state.get("positions") and state.get("last_scan_time", "").startswith("Nunca"):
            self.run_scan_and_sync(trigger_source="Arranque Inicial Automático")
        elif enable_network_init:
            try:
                self.reconcile_state_with_broker()
            except Exception as exc:
                self.store.append_log(f"Aviso en conciliación inicial de custodia: {exc}", "WARN")

    def reconcile_state_with_broker(self) -> dict[str, Any]:
        """Concilia el estado local contra la custodia real del bróker."""
        broker = self._get_broker()
        snapshot = broker.get_portfolio_snapshot()
        local_state = self.store.get_state()
        res = StateReconciliationService.reconcile(local_state, snapshot)
        if not res.in_sync and res.action_taken == "AUTO_ALIGNED":
            self.store.save_state(res.reconciled_state)
            self.store.append_log(res.summary_message, "WARN")
        self._reconcile_tactical_trades_with_positions(res.reconciled_state)
        return {
            "ok": True,
            "message": res.summary_message,
            "in_sync": res.in_sync,
            "action_taken": res.action_taken,
            "discrepancies_count": len(res.discrepancies),
            "summary": res.summary_message,
        }

    @staticmethod
    def _trade_is_in_custody(trade: dict[str, Any], custody_symbols: set[str]) -> bool:
        """Comprueba si una operación táctica está respaldada por custodia real (incluyendo cortos vía DXS3)."""
        sym = str(trade.get("symbol", "")).upper()
        if sym and sym in custody_symbols:
            return True
        direction = str(trade.get("direction", "LONG")).upper()
        engine_id = str(trade.get("engine_id", "")).upper()
        if (direction == "SHORT" or engine_id == "M3_BEAR_SHORT") and "DXS3" in custody_symbols:
            return True
        return False

    def _reconcile_tactical_trades_with_positions(self, state: dict[str, Any]) -> None:
        """Garantiza que ninguna señal táctica figure como abierta si no está en custodia real."""
        if not self.tactical_status_cache:
            return

        custody_symbols: set[str] = set()
        for p in state.get("positions", []):
            qty = float(p.get("shares", p.get("qty", 0.0)) or 0.0)
            if qty > 0:
                int_s = str(p.get("internal_symbol", "")).upper()
                brk_s = str(p.get("broker_symbol", p.get("symbol", ""))).upper()
                if int_s:
                    custody_symbols.add(int_s)
                if brk_s:
                    custody_symbols.add(brk_s)
                if brk_s in REVERSE_CUSTODY_TO_INTERNAL:
                    custody_symbols.add(REVERSE_CUSTODY_TO_INTERNAL[brk_s].upper())

        current_open = self.tactical_status_cache.get("open_trades", [])
        reconciled_open: list[dict[str, Any]] = []
        reconciled_keys: set[tuple[Any, Any, Any]] = set()
        prev_unadopted = list(self.tactical_status_cache.get("unadopted_trades", []))
        unadopted: list[dict[str, Any]] = []
        existing_unadopted_keys: set[tuple[Any, Any, Any]] = set()

        for ot in current_open:
            key = (ot.get("symbol"), ot.get("engine_id"), ot.get("entry_date"))
            if self._trade_is_in_custody(ot, custody_symbols):
                reconciled_open.append(ot)
                reconciled_keys.add(key)
            else:
                if key not in existing_unadopted_keys:
                    ot_copy = dict(ot)
                    ot_copy["unadopted"] = True
                    ot_copy["unadopted_reason"] = (
                        "Orden rechazada o no ejecutada en bróker (custodia en 0). Cartera protegida 100% en liquidez."
                    )
                    unadopted.append(ot_copy)
                    existing_unadopted_keys.add(key)

        # Re-adoptar operaciones marcadas temporalmente como no adoptadas (p.ej. por latencia post-fill en IBKR)
        # si la custodia real ahora confirma la posición (incluyendo cortos M3 vía DXS3).
        for u in prev_unadopted:
            key = (u.get("symbol"), u.get("engine_id"), u.get("entry_date"))
            if key in reconciled_keys:
                continue
            if self._trade_is_in_custody(u, custody_symbols):
                u_copy = dict(u)
                u_copy["unadopted"] = False
                u_copy.pop("unadopted_reason", None)
                reconciled_open.append(u_copy)
                reconciled_keys.add(key)
            elif key not in existing_unadopted_keys:
                unadopted.append(u)
                existing_unadopted_keys.add(key)

        self.tactical_status_cache["open_trades"] = reconciled_open
        self.tactical_status_cache["unadopted_trades"] = unadopted

        # Purgar señales teóricas de fechas anteriores a la época actual del entorno
        cfg = self.store.get_config()
        env_epoch = str(cfg.get("env_epoch_date", "") or "").strip()
        raw_signals = self.tactical_status_cache.get("signals_today", [])
        if raw_signals and env_epoch:
            self.tactical_status_cache["signals_today"] = [
                s
                for s in raw_signals
                if not (str(s.get("date", "") or "").strip() and str(s.get("date", "") or "").strip() < env_epoch)
            ]

    # -------------------------------------------------------------------------
    # GESTIÓN HORARIA Y CALENDARIO NYSE (DELEGADO A nyse_calendar.py)
    # -------------------------------------------------------------------------

    get_time_info = staticmethod(get_time_info)
    is_market_open_now = staticmethod(is_market_open_now)
    get_market_session_status = staticmethod(get_market_session_status)
    is_sentinel_window_now = staticmethod(is_sentinel_window_now)

    def _check_scheduled_clocks(self, cfg: dict[str, Any], now_ny: datetime) -> None:
        """Evalúa el Doble Contador: Reloj 1 (Alfa 15:55 NY) y Reloj 2 (Centinela Intradía)."""
        hhmm_ny = now_ny.strftime("%H:%M")
        today_ny_str = now_ny.strftime("%Y-%m-%d")
        target_ny = cfg.get("schedule_time_ny", "15:55")

        # Reloj 1: Disparo diario a la hora programada de cierre (con ventana catch-up de 5 min si hubo reinicio)
        is_target_time = False
        if hhmm_ny == target_ny:
            is_target_time = True
        elif target_ny == "15:55" and ("15:55" <= hhmm_ny < "16:00"):
            is_target_time = True
        else:
            try:
                t_h, t_m = map(int, target_ny.split(":"))
                now_m = now_ny.hour * 60 + now_ny.minute
                target_m = t_h * 60 + t_m
                if 0 <= (now_m - target_m) < 5:
                    is_target_time = True
            except Exception:
                is_target_time = hhmm_ny == target_ny

        if is_target_time and self._last_auto_run_date != today_ny_str:
            self._last_auto_run_date = today_ny_str
            t_info = self.get_time_info(target_ny)
            trigger_desc = f"Reloj Automático ({hhmm_ny} NY / {t_info['schedule_time_madrid']})"
            self.store.append_log(f"Disparando ciclo diario programado: {trigger_desc}", "INFO")
            self.run_scan_and_sync(trigger_source=trigger_desc)
            return

        # Reloj 2: Centinela Silencioso de Stops Intradía (cada N min entre 09:45 y 15:40 NY)
        if not cfg.get("intraday_sentinel_enabled", True):
            return
        interval = max(1, int(cfg.get("sentinel_interval_minutes", 15)))
        start_ny = str(cfg.get("sentinel_start_ny", "09:45"))
        end_ny = str(cfg.get("sentinel_end_ny", "15:40"))
        in_window, _ = self.is_sentinel_window_now(now_ny, start_ny=start_ny, end_ny=end_ny)
        slot_key = f"{today_ny_str} {hhmm_ny}"
        if in_window and (now_ny.minute % interval == 0) and self._last_sentinel_slot != slot_key:
            self._last_sentinel_slot = slot_key
            self.run_intraday_stop_sentinel(trigger_source=f"Centinela Intradía ({hhmm_ny} NY)")

    def _check_ibkr_health_watchdog(self, cfg: dict[str, Any], now_ts: float | None = None) -> None:
        """
        Vigila periódicamente la conectividad con IB Gateway cuando el bróker activo es IBKR.
        Tolera caídas breves (reinicio diario 06:00 AM / Cold Restart domingo) y alerta una vez
        tras >=10 min de caída sostenida, con recordatorio cada 6 h y aviso al restablecerse.
        """
        provider = str(cfg.get("broker_provider", "")).upper()
        if not provider.startswith("IBKR"):
            self._ibkr_down_since = None
            self._ibkr_down_alerted = False
            self._ibkr_last_down_alert = 0.0
            return

        now = float(now_ts if now_ts is not None else time.time())
        if now - self._ibkr_last_health_check < 300.0:
            return
        self._ibkr_last_health_check = now

        try:
            ok, conn_msg = self._get_broker().test_connection()
        except Exception as exc:
            ok = False
            conn_msg = str(exc).strip() or type(exc).__name__

        if ok:
            if self._ibkr_down_alerted:
                self._send_mobile_alert(f"<b>CONEXION IBKR RESTABLECIDA</b>\n{html.escape(conn_msg)}")
                self.store.append_log(f"Conexión bróker restablecida: {conn_msg}", "INFO")
            self._ibkr_down_since = None
            self._ibkr_down_alerted = False
            self._ibkr_last_down_alert = 0.0
            return

        if self._ibkr_down_since is None:
            self._ibkr_down_since = now
            return

        down_secs = now - self._ibkr_down_since
        if down_secs >= 600.0 and (not self._ibkr_down_alerted or (now - self._ibkr_last_down_alert) >= 21600.0):
            down_mins = max(1, int(round(down_secs / 60.0)))
            self._send_mobile_alert(
                "<b>ALERTA CONEXION IBKR</b>\n"
                f"• <b>Detalle:</b> {html.escape(conn_msg)}\n"
                f"• <b>Tiempo caido:</b> {down_mins} min sin respuesta\n"
                "• <b>Accion:</b> Revisa IBKR Mobile (2FA/sesion) o ejecuta "
                "<code>docker compose up -d</code> en <code>deploy/ib-gateway</code>."
            )
            if not self._ibkr_down_alerted:
                self.store.append_log(f"Watchdog IBKR: {conn_msg} ({down_mins} min)", "WARN")
            self._ibkr_down_alerted = True
            self._ibkr_last_down_alert = now

    def _scheduler_loop(self) -> None:
        """
        Bucle vigilante 24/7 con Arquitectura de Doble Contador:
          - Reloj 1 (Alfa): 15:55 America/New_York (entradas, targets y rebalanceo Core).
          - Reloj 2 (Riesgo): Cada 15 min (09:45–15:40 NY) vigilando en silencio stops tácticos.
        """
        while True:
            try:
                cfg = self.store.get_config()
                if cfg.get("bot_running", True):
                    try:
                        now_ny = datetime.now(ZoneInfo("America/New_York"))
                    except Exception:
                        now_ny = datetime.now()
                    self._check_scheduled_clocks(cfg, now_ny)
                    self._check_ibkr_health_watchdog(cfg)
            except Exception as exc:
                self.store.append_log(f"Error en bucle horario: {exc}", "ERROR")
            time.sleep(25)

    # -------------------------------------------------------------------------
    # MONITOR DE PULSO DE MERCADO EN VIVO (MARKET PULSE)
    # -------------------------------------------------------------------------

    def refresh_market_pulse(self) -> dict[str, Any]:
        """
        Consulta concurrentemente cotizaciones reales en vivo y variaciones del día (% de cambio)
        para el universo de activos (SPY, QQQ, VIX, VIX3M, GLD, TLT, USO, ZS).
        Actualiza `self.latest_prices` con precios reales de mercado.
        """
        from concurrent.futures import ThreadPoolExecutor

        symbols_map = {
            "SPY": "SPY",
            "QQQ": "QQQ",
            "VIX": "%5EVIX",
            "VIX3M": "%5EVIX3M",
            "GLD": "GLD",
            "TLT": "TLT",
            "USO": "USO",
            "ZS": "ZS%3DF",
            "BTC": "BTC-USD",
        }

        def _fetch_one(item: tuple[str, str]) -> tuple[str, dict[str, Any], float | None]:
            sym, y_sym = item
            try:
                # Usar range=1d para que chartPreviousClose corresponda a la sesión anterior exacta (ayer)
                # y no a hace 5 días (lo que falseaba el cambio diario con range=5d).
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{y_sym}?interval=1d&range=1d"
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=3.5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))["chart"]["result"][0]["meta"]
                    px = data.get("regularMarketPrice")
                    prev = data.get("chartPreviousClose") or data.get("previousClose")
                    pct_direct = data.get("regularMarketChangePercent")
                    if px is not None:
                        px_val = round(float(px), 2)
                        prev_val = round(float(prev), 2) if prev is not None else px_val
                        if pct_direct is not None:
                            pct = round(float(pct_direct), 2)
                        elif prev_val and px_val:
                            pct = round(((px_val - prev_val) / prev_val) * 100.0, 2)
                        else:
                            pct = 0.0
                        return (
                            sym,
                            {
                                "price": px_val,
                                "prev_close": prev_val,
                                "change_pct": pct,
                            },
                            px_val,
                        )
            except Exception:
                pass
            fallback_px = self.latest_prices.get(sym, 100.0)
            return (
                sym,
                {"price": fallback_px, "prev_close": fallback_px, "change_pct": 0.0},
                None,
            )

        pulse: dict[str, Any] = {}
        success_count = 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            for sym, entry, px_val in pool.map(_fetch_one, list(symbols_map.items())):
                if px_val is not None:
                    self.latest_prices[sym] = px_val
                    success_count += 1
                pulse[sym] = entry

        if success_count == 0:
            self._pulse_consecutive_failures += 1
            if self._pulse_consecutive_failures == 3:
                self.store.append_log(
                    "Advertencia de datos: 3 fallos consecutivos en cotizaciones de Yahoo Finance. Operando con precios en caché local.",
                    "WARN",
                )
        else:
            self._pulse_consecutive_failures = 0

        self.market_pulse_cache = pulse
        return pulse

    def _get_broker(self) -> BaseBrokerAdapter:
        """Instancia el adaptador de bróker configurado (Simulador Paper Local o Interactive Brokers)."""
        cfg = self.store.get_config()
        provider = str(cfg.get("broker_provider", "IBKR_PAPER")).upper()
        if provider == "IBKR_PAPER":
            return IBKRBrokerAdapter(self.store, self.latest_prices, mode="PAPER")
        if provider == "IBKR_LIVE":
            return IBKRBrokerAdapter(self.store, self.latest_prices, mode="LIVE_REAL")
        if provider == "LOCAL_PAPER":
            return LocalPaperBrokerAdapter(self.store, self.latest_prices)
        return IBKRBrokerAdapter(self.store, self.latest_prices, mode="PAPER")

    # -------------------------------------------------------------------------
    # CÁLCULO DE ASIGNACIÓN OBJETIVO (CARTERA TARGET DINÁMICA M1-M5 + CORE)
    # -------------------------------------------------------------------------

    @staticmethod
    def _build_fallback_core_targets(live_scan: dict[str, Any]) -> dict[str, dict[str, Any]]:
        core_alloc = live_scan.get("core_allocation", {"SPY": 85.0, "QQQ": 15.0})
        targets: dict[str, dict[str, Any]] = {}
        for sym, pct in core_alloc.items():
            if pct > 0:
                targets[sym] = {
                    "weight": round(float(pct) / 100.0, 4),
                    "direction": "LONG",
                    "motor": "CORE_BULL",
                    "reason": f"Nucleo Inteligente Modo 3 Elite ({live_scan.get('vts_state', 'Contango')})",
                }
        return targets

    @staticmethod
    def _build_enriched_live_universe(
        raw_universe: dict[str, list[MarketBar]],
    ) -> tuple[dict[str, Any], str]:
        vix_slice = raw_universe.get("VIX", [])[-450:]
        vix3m_slice = raw_universe.get("VIX3M", [])[-450:]
        feature_engine = QuantFeatureEngine(vix_bars=vix_slice, vix3m_bars=vix3m_slice)
        enriched_universe: dict[str, Any] = {}
        live_start_date = "2007-01-01"
        for sym, bars in raw_universe.items():
            if sym in ("VIX", "VIX3M"):
                continue
            sliced = bars[-450:] if len(bars) > 450 else bars
            enriched_universe[sym] = feature_engine.enrich_series(sliced)
            if sym == "SPY" and len(sliced) > 210:
                live_start_date = sliced[205].date
        return enriched_universe, live_start_date

    @staticmethod
    def _apply_intraday_stops_to_universe(
        raw_universe: dict[str, list[MarketBar]],
        stops_today: list[dict[str, Any]],
        today_ny_str: str,
    ) -> None:
        """Refleja excursiones intradía que dispararon stops hoy para coherencia con el cierre 15:55 NY."""
        for st_item in stops_today:
            sym = str(st_item.get("symbol") or "")
            bars = raw_universe.get(sym)
            if not bars:
                continue
            trig_px = float(st_item.get("internal_trigger_price") or st_item.get("trigger_price") or 0.0)
            if trig_px <= 0.0:
                continue
            direction = str(st_item.get("direction", "LONG"))
            last_b = bars[-1]
            if last_b.date == today_ny_str:
                if direction == "LONG":
                    last_b.low = min(last_b.low, trig_px)
                else:
                    last_b.high = max(last_b.high, trig_px)
            elif last_b.date < today_ny_str:
                bars.append(
                    MarketBar(
                        date=today_ny_str,
                        open=last_b.close,
                        high=max(last_b.close, trig_px),
                        low=min(last_b.close, trig_px),
                        close=trig_px,
                        adj_close=trig_px,
                        volume=0,
                    )
                )

    @staticmethod
    def _suppress_same_day_stopped_reentries(
        live_res: dict[str, Any],
        stops_today: list[dict[str, Any]],
        today_ny_str: str,
    ) -> None:
        """Evita reabrir en el mismo día (whipsaw) un activo cuyo stop táctico saltó horas antes."""
        if not stops_today:
            return
        stopped_syms = {str(x.get("symbol")) for x in stops_today if x.get("symbol")}
        targets = live_res.get("targets", {})
        for sym in list(targets.keys()):
            if sym not in stopped_syms:
                continue
            info = targets[sym]
            if info.get("tactical_motor") and info.get("entry_date") == today_ny_str:
                core_w = float(info.get("core_weight", 0.0))
                if core_w > 0.001:
                    targets[sym] = {
                        "weight": round(core_w, 4),
                        "tactical_weight": 0.0,
                        "core_weight": round(core_w, 4),
                        "direction": "LONG",
                        "motor": "CORE_BULL",
                        "tactical_motor": "",
                        "stop_price": 0.0,
                        "reason": f"Tramo Core mantenido (cooldown intradía activo tras stop en {sym})",
                    }
                else:
                    del targets[sym]

        tactical = live_res.get("tactical", {})
        if "open_trades" in tactical:
            tactical["open_trades"] = [
                ot
                for ot in tactical["open_trades"]
                if not (ot.get("symbol") in stopped_syms and ot.get("entry_date") == today_ny_str)
            ]
        tactical["target_weights"] = {k: round(v["weight"] * 100.0, 1) for k, v in targets.items()}

    def _evaluate_live_engine(self, refresh_remote: bool = True) -> dict[str, dict[str, Any]]:
        """Evalúa en vivo barras diarias y calcula la asignación del Core y motores tácticos."""
        cfg = self.store.get_config()
        enabled = cfg.get("enabled_motors", {})
        base_risk_pct = float(cfg.get("risk_per_trade_pct", 2.5))
        max_fast = float(cfg.get("max_fast_slot_pct", 55.0)) / 100.0
        max_cta = float(cfg.get("max_cta_slot_pct", 40.0)) / 100.0

        try:
            today_ny_str = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        except Exception:
            today_ny_str = datetime.now().strftime("%Y-%m-%d")

        if refresh_remote:
            raw_universe = self.repo.refresh_universe_live(
                completed_before=today_ny_str, fallback_prices=self.latest_prices
            )
        else:
            raw_universe = {sym: self.repo._read_cache(sym) for sym in MarketDataRepository.UNIVERSE_CONFIG.keys()}
            raw_universe = {sym: [MarketBar(**item) for item in rows] for sym, rows in raw_universe.items() if rows}

        # Fallback seguro si aún no existen series históricas en disco
        if "SPY" not in raw_universe or len(raw_universe.get("SPY", [])) < 210:
            live_scan = self.live_scan_cache or self.summary_data.get("live_scan", {})
            return self._build_fallback_core_targets(live_scan)

        # Sincronizar stops intradía disparados hoy para evitar discrepancia con el cierre 15:55 NY
        state = self.store.get_state()
        stops_today = [x for x in state.get("intraday_stops_triggered", []) if str(x.get("date", "")) == today_ny_str]
        if stops_today:
            self._apply_intraday_stops_to_universe(raw_universe, stops_today, today_ny_str)

        # Sincronizar latest_prices con el último cierre disponible
        for sym, bars in raw_universe.items():
            if bars and sym not in self.market_pulse_cache:
                self.latest_prices[sym] = round(float(bars[-1].close), 2)

        enriched_universe, live_start_date = self._build_enriched_live_universe(raw_universe)
        portfolio_engine = AegisPortfolioEngine(enriched_universe=enriched_universe, start_date=live_start_date)
        live_res = portfolio_engine.compute_live_portfolio(
            enabled_motors=enabled,
            base_risk_pct=base_risk_pct,
            max_fast_weight=max_fast,
            max_cta_weight=max_cta,
            max_slots=3,
        )
        if stops_today:
            self._suppress_same_day_stopped_reentries(live_res, stops_today, today_ny_str)

        # Filtrado de señales tácticas y conciliación contra custodia real
        env_epoch = str(cfg.get("env_epoch_date", "") or "").strip()
        custody_symbols = {
            str(p.get("internal_symbol", p.get("symbol", ""))).upper()
            for p in state.get("positions", [])
            if float(p.get("shares", p.get("qty", 0.0)) or 0.0) > 0
        }
        for p in state.get("positions", []):
            bs = str(p.get("broker_symbol", "")).upper()
            if bs in REVERSE_CUSTODY_TO_INTERNAL:
                custody_symbols.add(REVERSE_CUSTODY_TO_INTERNAL[bs].upper())

        open_trades = live_res["tactical"].get("open_trades", [])
        unadopted_symbols = set()

        # Órdenes de hoy que fueron rechazadas o canceladas por el bróker
        today_rejected_symbols = set()
        for ord_h in state.get("orders_history", []):
            if str(ord_h.get("time", ""))[:10] == today_ny_str and ord_h.get("status") in (
                "REJECTED",
                "CANCELLED",
                "APICANCELLED",
                "INACTIVE",
            ):
                s = str(ord_h.get("symbol", "")).upper()
                today_rejected_symbols.add(s)
                if s in REVERSE_CUSTODY_TO_INTERNAL:
                    today_rejected_symbols.add(REVERSE_CUSTODY_TO_INTERNAL[s].upper())

        for ot in open_trades:
            entry_d = str(ot.get("entry_date", "") or "")
            sym = str(ot.get("symbol", "")).upper()
            if not self._trade_is_in_custody(ot, custody_symbols):
                if env_epoch and entry_d and entry_d < env_epoch:
                    ot["unadopted"] = True
                    ot["unadopted_reason"] = (
                        f"Señal previa a la época del entorno ({entry_d} < {env_epoch}). "
                        "No adoptada para evitar persecución tardía."
                    )
                    unadopted_symbols.add(sym)
                elif entry_d and entry_d < today_ny_str:
                    ot["unadopted"] = True
                    ot["unadopted_reason"] = (
                        f"Señal histórica ({entry_d}) inexistente en custodia real del bróker. "
                        "No adoptada para preservar integridad patrimonial."
                    )
                    unadopted_symbols.add(sym)
                elif sym in today_rejected_symbols:
                    ot["unadopted"] = True
                    ot["unadopted_reason"] = (
                        "Orden rechazada o cancelada por el bróker hoy. Cartera protegida 100% en liquidez."
                    )
                    unadopted_symbols.add(sym)
                else:
                    ot["unadopted"] = False
            else:
                ot["unadopted"] = False

        # Si hay señales tácticas no adoptadas, omitir su peso de targets
        if unadopted_symbols:
            for sym in list(live_res["targets"].keys()):
                if sym in unadopted_symbols:
                    core_w = float(live_res["targets"][sym].get("core_weight", 0.0) or 0.0)
                    if core_w > 0.001:
                        live_res["targets"][sym]["weight"] = round(core_w, 4)
                        live_res["targets"][sym]["tactical_weight"] = 0.0
                        live_res["targets"][sym]["motor"] = "CORE_BULL"
                        live_res["targets"][sym]["reason"] = (
                            f"Núcleo Inteligente Modo 3 Élite ({live_res['live_scan'].get('vts_state', 'CONTANGO')})"
                        )
                    else:
                        del live_res["targets"][sym]

            # Recalcular target_weights en el resumen táctico
            live_res["tactical"]["target_weights"] = {
                k: round(v["weight"] * 100.0, 1) for k, v in live_res["targets"].items()
            }

        # Para la interfaz y reporte de ejecución, open_trades contiene ÚNICAMENTE señales activas de este entorno.
        # Las señales teóricas previas no adoptadas se archivan en unadopted_trades para no distorsionar la visualización.
        live_res["tactical"]["unadopted_trades"] = [ot for ot in open_trades if ot.get("unadopted")]
        live_res["tactical"]["open_trades"] = [ot for ot in open_trades if not ot.get("unadopted")]

        # Purgar de signals_today señales anteriores a env_epoch o símbolos no adoptados
        raw_sig = live_res["tactical"].get("signals_today", [])
        if raw_sig:
            live_res["tactical"]["signals_today"] = [
                s
                for s in raw_sig
                if not (
                    (env_epoch and str(s.get("date", "") or "").strip() < env_epoch)
                    or str(s.get("symbol", "")).upper() in unadopted_symbols
                )
            ]

        self.live_scan_cache = live_res["live_scan"]
        self.tactical_status_cache = live_res["tactical"]
        return live_res["targets"]

    def reset_tactical_cache_for_env_switch(self, new_env: str) -> None:
        """
        Limpia las cachés tácticas e inicializa de forma limpia el estado al conmutar de entorno
        (PAPER vs LIVE_REAL), estableciendo una nueva época para no arrastrar señales viejas.
        """
        with self._scan_lock:
            self.tactical_status_cache = {}
            self.live_scan_cache = {}
            self.market_pulse_cache = {}

            target_state_path = self.store.get_state_path(new_env)
            if not os.path.exists(target_state_path):
                fresh = self.store._default_state()
                cfg = self.store.get_config()
                cap = float(cfg.get("allocated_capital_usd", 10000.0))
                fresh["account"]["initial_capital"] = cap
                fresh["account"]["cash_usd"] = cap
                fresh["account"]["total_equity_usd"] = cap
                fresh["account"]["peak_equity_usd"] = cap
                self.store.save_state(fresh)

            self.store.append_log(
                f"Entorno reiniciado a {new_env}. Caché táctica purgada y época de señales actualizada.",
                "INFO",
            )
            try:
                self._evaluate_live_engine(refresh_remote=False)
            except Exception:
                pass

    @staticmethod
    def _build_simulated_targets(
        simulate_motor: str,
        enabled: dict[str, bool],
        max_fast: float,
        max_cta: float,
    ) -> dict[str, dict[str, Any]] | None:
        """Genera asignaciones de prueba cuando el usuario pulsa simulación en sandbox."""
        if not enabled.get(simulate_motor, True):
            return None

        simulations = {
            "M1_PULLBACK": {
                "QQQ": {
                    "weight": max_fast,
                    "direction": "LONG",
                    "motor": "M1_PULLBACK",
                    "reason": "Motor 1 (Pullback): RSI(2)<10 + 3 dias de caida en tendencia alcista",
                },
                "SPY": {
                    "weight": round(1.0 - max_fast, 2),
                    "direction": "LONG",
                    "motor": "CORE_BULL",
                    "reason": "Core Inteligente S&P 500 (Tendencia alcista en contango)",
                },
            },
            "M2_VIX_DIV": {
                "SPY": {
                    "weight": max_fast,
                    "direction": "LONG",
                    "motor": "M2_VIX_DIV",
                    "reason": "Motor 2 (Divergencia VIX): Compresion de VIX desde pico 5d con RSI(2)<20",
                },
                "QQQ": {
                    "weight": round(1.0 - max_fast, 2),
                    "direction": "LONG",
                    "motor": "CORE_BULL",
                    "reason": "Core Inteligente Nasdaq 100",
                },
            },
            "M4_CTA_TREND": {
                "ZS": {
                    "weight": max_cta,
                    "direction": "LONG",
                    "motor": "M4_CTA_TREND",
                    "reason": "Motor 4 (CTA Materias Primas): Ruptura Donchian 20d en Soja (ETF SOYB)",
                },
                "USO": {
                    "weight": 0.25,
                    "direction": "LONG",
                    "motor": "M4_CTA_TREND",
                    "reason": "Motor 4 (CTA Materias Primas): Tendencia alcista en Petroleo (USO)",
                },
                "SPY": {
                    "weight": round(1.0 - max_cta - 0.25, 2),
                    "direction": "LONG",
                    "motor": "CORE_BULL",
                    "reason": "Core Inteligente S&P 500",
                },
            },
            "M5_VOL_CRUSH": {
                "SPY": {
                    "weight": max_fast,
                    "direction": "LONG",
                    "motor": "M5_VOL_CRUSH",
                    "reason": "Motor 5 (Vol-Crush Institucional): Colapso VIX/VIX3M > 5%",
                },
                "QQQ": {
                    "weight": round(1.0 - max_fast, 2),
                    "direction": "LONG",
                    "motor": "CORE_BULL",
                    "reason": "Core Nasdaq 100",
                },
            },
            "M3_BEAR_SHORT": {
                "QQQ": {
                    "weight": 0.35,
                    "direction": "SHORT",
                    "motor": "M3_BEAR_SHORT",
                    "reason": "Motor 3 (Corto en Crisis): Agotamiento de rebote en mercado bajista",
                },
                "GLD": {
                    "weight": max_cta,
                    "direction": "LONG",
                    "motor": "M4_CTA_TREND",
                    "reason": "Motor 4 (Refugio en Oro GLD durante crisis)",
                },
            },
            "M6_TOTM": {
                "QQQ": {
                    "weight": max_fast,
                    "direction": "LONG",
                    "motor": "M6_TOTM",
                    "reason": "Motor 6 (Flujo Fin de Mes TOTM): Debilidad RSI(2)<35 previa a flujos institucionales",
                },
                "SPY": {
                    "weight": round(1.0 - max_fast, 2),
                    "direction": "LONG",
                    "motor": "CORE_BULL",
                    "reason": "Core Inteligente S&P 500 (Ventana TOTM en Contango)",
                },
            },
        }
        return simulations.get(simulate_motor)

    def compute_target_portfolio(
        self, simulate_motor: str | None = None, refresh_remote: bool = True
    ) -> dict[str, dict[str, Any]]:
        """Calcula las ponderaciones objetivo de la cartera."""
        if simulate_motor:
            cfg = self.store.get_config()
            sim_targets = self._build_simulated_targets(
                simulate_motor=simulate_motor,
                enabled=cfg.get("enabled_motors", {}),
                max_fast=float(cfg.get("max_fast_slot_pct", 55.0)) / 100.0,
                max_cta=float(cfg.get("max_cta_slot_pct", 40.0)) / 100.0,
            )
            if sim_targets is not None:
                return sim_targets

        # Evaluación dinámica en vivo de Motores M1–M6 + Core Modo 3 Élite
        return self._evaluate_live_engine(refresh_remote=refresh_remote)

    # -------------------------------------------------------------------------
    # CONSTRUCCIÓN DE NOTIFICACIONES (DELEGADO A alert_formatters.py)
    # -------------------------------------------------------------------------

    _format_currency_signal = staticmethod(_format_currency_signal)
    _format_pulse_section = staticmethod(format_pulse_section)
    _format_positions_section = staticmethod(format_positions_section)
    _format_orders_section = staticmethod(format_orders_section)
    _build_closed_trade_notification = staticmethod(build_closed_trade_notification)

    def _build_notification_message(
        self,
        trigger_source: str,
        orders: list[dict[str, Any]],
        pulse: dict[str, Any],
        state_after: dict[str, Any],
        direct_reason: str | None = None,
    ) -> str:
        """Construye un mensaje informativo e institucional para Signal y Telegram."""
        t_info = self.get_time_info()
        lines = [
            "🦅 <b>AEGIS-QUANT | REPORTE DE CIERRE</b>",
            f"🕒 {t_info['schedule_time_ny']} | {t_info['schedule_time_madrid']}",
            f"📌 Origen: {trigger_source}",
        ]

        if t_info.get("is_dst_mismatch"):
            lines.append(f"⚠️ {t_info['mismatch_notice']}")

        lines.extend(self._format_pulse_section(pulse))

        # Rendimiento de la cartera
        acct = state_after.get("account", {})
        eq = float(acct.get("total_equity_usd", 10000.0))
        tot_ret = float(acct.get("total_return_pct", 0.0))
        dd = float(acct.get("current_dd_pct", 0.0))
        cash = float(acct.get("cash_usd", 0.0))

        lines.extend(
            [
                "",
                "💼 <b>ESTADO DE CARTERA:</b>",
                f"• Capital Total: <b>{_format_currency_signal(eq)}</b> (Retorno: {tot_ret:+.2f}%)",
                f"• Efectivo (Cash): {_format_currency_signal(cash)} | Max Drawdown: {dd:.2f}%",
            ]
        )
        lines.extend(self._format_positions_section(state_after.get("positions", [])))

        lines.append("")
        tactical_info = getattr(self, "tactical_status_cache", None) or {}
        open_tactical = [t for t in (tactical_info.get("open_trades") or []) if not t.get("unadopted")]
        if open_tactical:
            lines.append(f"🧠 <b>MOTORES TÁCTICOS ACTIVOS ({len(open_tactical)}):</b>")
            for ot in open_tactical:
                lines.append(
                    f"• <b>{ot['engine_id']}</b> en {ot['symbol']} ({ot['direction']}, {ot['weight_pct']:.1f}%): {ot['reason']}"
                )
            lines.append("")

        lines.extend(self._format_orders_section(orders, direct_reason))
        return "\n".join(lines)

    # -------------------------------------------------------------------------
    # EJECUCIÓN Y ESCANEO EN VIVO (RUN SCAN & SYNC)
    # -------------------------------------------------------------------------

    @staticmethod
    def _explain_no_trade_reason(
        regime: str,
        pos: list[dict[str, Any]],
        cash_pct: float,
        open_tactical: list[dict[str, Any]],
    ) -> str:
        """Determina la explicación semántica precisa de por qué no hubo operaciones hoy."""
        if pos:
            pos_desc = ", ".join(
                [
                    f"{p.get('broker_symbol', p.get('internal_symbol'))} ({float(p.get('weight_pct', 0.0)):.1f}%)"
                    for p in pos
                ]
            )
            if open_tactical:
                return (
                    f"Sin cambios. Posiciones activas mantenidas: {pos_desc} (Efectivo: {cash_pct:.1f}%). "
                    "Razón: Operaciones tácticas en curso siguiendo su plan de salida (stops y targets vigentes; sin nuevas señales hoy)."
                )
            if regime in ("BULL_QUIET_CONTANGO", "BULL_MODERATE_VOL"):
                return (
                    f"Sin rotación necesaria. Posiciones activas mantenidas: {pos_desc} (Efectivo: {cash_pct:.1f}%). "
                    "Razón: Cartera ya alineada al 100% con los pesos óptimos del régimen alcista."
                )
            return (
                f"Sin cambios. Posiciones activas mantenidas: {pos_desc} (Efectivo: {cash_pct:.1f}%). "
                f"Razón: Asignación alineada al régimen actual ({regime}); sin rotación hoy."
            )

        regime_reasons = {
            "BEAR_DEFENSIVE": (
                "Sin operaciones. Cartera al 100% en liquidez/efectivo. "
                "Razón: Mercado en régimen defensivo (SPY por debajo de SMA-50) y ningún motor táctico (M1–M6) activó señal de entrada."
            ),
            "BEAR_CRISIS_BACKWARDATION": (
                "Sin operaciones. Cartera al 100% en liquidez/efectivo. "
                "Razón: Alerta institucional por pánico/backwardation (VIX/VIX3M >= 1.0); capital completamente preservado."
            ),
            "BULL_QUIET_CONTANGO": (
                "Sin operaciones. Cartera temporalmente al 100% en liquidez/efectivo en espera de la siguiente señal táctica o rebalanceo Core."
            ),
            "BULL_MODERATE_VOL": (
                "Sin operaciones. Cartera temporalmente al 100% en liquidez/efectivo en espera de la siguiente señal táctica o rebalanceo Core."
            ),
        }
        return regime_reasons.get(
            regime,
            "Sin operaciones. Cartera al 100% en liquidez/efectivo protegida; sin señales activas hoy.",
        )

    def _handle_closed_market_scan(self, trigger_source: str, closed_reason: str) -> dict[str, Any]:
        """Gestiona el reporte y notificación cuando Wall Street está cerrado."""
        pulse = self.market_pulse_cache or self.refresh_market_pulse()
        state = self.store.get_state()
        pos = state.get("positions", [])
        if pos:
            pos_desc = ", ".join(
                [
                    f"{p.get('broker_symbol', p.get('internal_symbol'))} ({float(p.get('weight_pct', 0.0)):.1f}%)"
                    for p in pos
                ]
            )
            direct_reason = f"{closed_reason} Posiciones activas mantenidas sin cambios: {pos_desc}."
        else:
            direct_reason = f"{closed_reason} Cartera al 100% en liquidez/efectivo protegido."

        full_msg = self._build_notification_message(trigger_source, [], pulse, state, direct_reason=direct_reason)
        self._send_mobile_alert(full_msg)
        self.store.append_log(f"Reporte diario emitido: {closed_reason}", "INFO")
        cfg = self.store.get_config()
        return {
            "ok": True,
            "mode": cfg.get("execution_mode", "AUTO_100"),
            "orders_count": 0,
            "message": direct_reason,
        }

    def _handle_copilot_proposal(self, trigger_source: str, targets: dict[str, Any]) -> dict[str, Any]:
        """Registra y alerta sobre una propuesta pendiente de confirmación manual en modo Copiloto."""
        state = self.store.get_state()
        proposal = {
            "id": f"PROP-{int(time.time())}",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "trigger_source": trigger_source,
            "targets": targets,
        }
        state["pending_confirmations"] = [proposal]
        self.store.save_state(state)
        msg = f"Modo Copiloto: Propuesta lista ({trigger_source}). Esperando confirmacion web."
        self.store.append_log(msg, "INFO")
        self._send_mobile_alert(
            f"<b>AEGIS-QUANT (COPILOTO)</b>\nPropuesta generada ({trigger_source}).\n"
            "Revisa el Centro de Mando Web para confirmar la operativa."
        )
        return {"ok": True, "mode": "COPILOT_CONFIRM", "message": msg}

    def _dispatch_closed_trade_alerts(self, orders: list[dict[str, Any]], state_after: dict[str, Any]) -> None:
        """Envía notificaciones móviles individuales (🟢 / 🔴) por cada operación cerrada."""
        closed_orders = [o for o in orders if o.get("is_closed_trade")]
        if not closed_orders:
            return
        now_day = datetime.now().strftime("%Y-%m-%d")
        fx_rate = ECBExchangeRateProvider(self.store.data_dir, allow_network=False).get_eur_usd_rate(now_day)
        total_eq = float(state_after.get("account", {}).get("total_equity_usd", 10000.0))
        for co in closed_orders:
            self._send_mobile_alert(self._build_closed_trade_notification(co, total_eq, fx_rate))

    def _build_rejected_order_notification(self, ro: dict[str, Any], state: dict[str, Any]) -> str:
        sym = ro.get("symbol", "N/A")
        isin = ro.get("isin", "")
        isin_str = f" ({isin})" if isin else ""
        side = ro.get("side", "BUY")
        qty = ro.get("qty", 0)
        px = float(ro.get("limit_price") or ro.get("price") or 0.0)
        curr = ro.get("currency", "EUR")
        motor = ro.get("motor", "DESCONOCIDO")
        reason = ro.get("error_message") or ro.get("reason") or "Descartada por bróker"
        cash = float(state.get("account", {}).get("cash_usd", 0.0))
        total_eq = float(state.get("account", {}).get("total_equity_usd", 1.0))
        cash_pct = round((cash / max(1.0, total_eq)) * 100.0, 1)

        return (
            f"🚨 ALERTA CRÍTICA: Orden rechazada en Interactive Brokers\n\n"
            f"• Activo: {sym}{isin_str}\n"
            f"• Operación: {side} {qty} uds @ {px:.2f} {curr}\n"
            f"• Motor: {motor}\n"
            f"• Motivo IBKR: {reason}\n\n"
            f"⚠️ La orden fue descartada por IBKR. La posición NO se ha abierto y tu capital permanece al {cash_pct}% en liquidez.\n"
            f"Por favor, atiende a lo que está ocurriendo en el bróker."
        )

    def _dispatch_rejected_order_alerts(self, state_after: dict[str, Any]) -> None:
        """Despacha alerta crítica inmediata ante cualquier orden rechazada por IBKR."""
        last_rejected = state_after.get("last_rejected_orders", [])
        if not last_rejected:
            return
        for ro in last_rejected:
            msg = self._build_rejected_order_notification(ro, state_after)
            self._send_mobile_alert(msg)

    def _resolve_position_stop(self, p: dict[str, Any]) -> tuple[str, float, float]:
        """Devuelve (tactical_motor, broker_stop_price, internal_stop_price) para una posición."""
        tac_motor = str(p.get("tactical_motor") or "").strip()
        if not tac_motor:
            raw_m = str(p.get("motor") or "").strip()
            if raw_m.startswith("M") and "_" in raw_m:
                tac_motor = raw_m.split("+")[0]
        if not tac_motor:
            return "", 0.0, 0.0

        b_stop = float(p.get("stop_price") or 0.0)
        int_stop = float(p.get("internal_stop_price") or b_stop)
        if b_stop <= 0.0:
            int_sym = p.get("internal_symbol")
            b_sym = p.get("broker_symbol")
            for ot in (self.tactical_status_cache or {}).get("open_trades", []):
                if ot.get("symbol") == int_sym and ot.get("engine_id") == tac_motor:
                    int_stop = float(ot.get("stop_price") or 0.0)
                    b_stop = round(int_stop / 45.0, 2) if (int_sym == "ZS" and b_sym == "SOYB") else int_stop
                    break
        return tac_motor, b_stop, int_stop

    @staticmethod
    def _build_post_stop_targets(
        positions: list[dict[str, Any]],
        breached_map: dict[str, dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        """Construye la cartera objetivo tras cerrar únicamente los tramos tácticos cuyos stops saltaron."""
        post_targets: dict[str, dict[str, Any]] = {}
        for p in positions:
            int_sym = p["internal_symbol"]
            if int_sym not in breached_map:
                w = round(float(p.get("weight_pct", 0.0)) / 100.0, 4)
                if w <= 0.001:
                    continue
                tac_w = round(float(p.get("tactical_weight_pct", 0.0)) / 100.0, 4)
                core_w = round(float(p.get("core_weight_pct", 0.0)) / 100.0, 4)
                post_targets[int_sym] = {
                    "weight": w,
                    "tactical_weight": tac_w,
                    "core_weight": core_w,
                    "direction": p.get("direction", "LONG"),
                    "motor": p.get("motor", "CORE_BULL"),
                    "tactical_motor": p.get("tactical_motor", ""),
                    "stop_price": float(p.get("internal_stop_price") or p.get("stop_price") or 0.0),
                    "reason": p.get("reason", "Posición mantenida"),
                }
                continue

            b_info = breached_map[int_sym]
            core_w = round(float(p.get("core_weight_pct", 0.0)) / 100.0, 4)
            if core_w > 0.001:
                post_targets[int_sym] = {
                    "weight": core_w,
                    "tactical_weight": 0.0,
                    "core_weight": core_w,
                    "direction": "LONG",
                    "motor": "CORE_BULL",
                    "tactical_motor": "",
                    "stop_price": 0.0,
                    "reason": (
                        f"Stop Loss Intradía en {b_info['motor']} "
                        f"(${b_info['trigger_price']:.2f} vs stop ${b_info['stop_price']:.2f}); tramo Core preservado"
                    ),
                }
        return post_targets

    def run_intraday_stop_sentinel(
        self,
        trigger_source: str = "Centinela Intradía",
        refresh_pulse: bool = True,
    ) -> dict[str, Any]:
        """
        Reloj 2 (Centinela Silencioso de Riesgo Intradía):
        Vigila en silencio el stop_price (ATR / Trailing) de las posiciones tácticas abiertas.
        No abre entradas ni toma beneficios prematuros; si ningún stop es vulnerado, retorna en silencio.
        """
        with self._scan_lock:
            try:
                now_ny = datetime.now(ZoneInfo("America/New_York"))
            except Exception:
                now_ny = datetime.now()
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            today_ny_str = now_ny.strftime("%Y-%m-%d")
            hhmm_ny = now_ny.strftime("%H:%M")

            state = self.store.get_state()
            positions = state.get("positions", [])
            if not positions:
                state["sentinel_last_check"] = {
                    "time": now_str,
                    "ny_time": hhmm_ny,
                    "checked": 0,
                    "triggered": 0,
                    "result": "En reposo (100% Liquidez)",
                }
                self.store.save_state(state)
                return {
                    "ok": True,
                    "checked": 0,
                    "triggered": 0,
                    "orders_count": 0,
                    "message": "Centinela Intradía en reposo: sin posiciones abiertas.",
                }

            if refresh_pulse:
                self.refresh_market_pulse()
            broker = self._get_broker()
            state = broker.get_portfolio_snapshot()
            positions = state.get("positions", [])

            checked_count = 0
            breached_map: dict[str, dict[str, Any]] = {}
            for p in positions:
                tac_motor, b_stop, int_stop = self._resolve_position_stop(p)
                if not tac_motor or b_stop <= 0.0:
                    continue
                checked_count += 1
                curr_px = float(p.get("current_price", 0.0))
                direction = str(p.get("direction", "LONG"))
                # Guarda defensiva: precio debe ser estrictamente positivo para evaluar rotura de stop
                breached = (0.0 < curr_px <= b_stop) if direction == "LONG" else (curr_px >= b_stop > 0.0)
                if breached:
                    int_sym = p["internal_symbol"]
                    b_sym = str(p.get("broker_symbol", "")).upper()
                    if str(p.get("currency", "USD")).upper() == "EUR" and int_stop > 0.0 and b_stop > 0.0:
                        if b_sym == "DXS3":
                            int_trig = round(int_stop * (b_stop / max(0.01, curr_px)), 2)
                        else:
                            int_trig = round(int_stop * (curr_px / b_stop), 2)
                    elif int_sym == "ZS" and b_sym == "SOYB":
                        int_trig = round(curr_px * 45.0, 2)
                    else:
                        int_trig = curr_px
                    breached_map[int_sym] = {
                        "date": today_ny_str,
                        "time_ny": hhmm_ny,
                        "symbol": int_sym,
                        "broker_symbol": p["broker_symbol"],
                        "motor": tac_motor,
                        "direction": "SHORT" if b_sym == "DXS3" else direction,
                        "stop_price": b_stop,
                        "internal_stop_price": int_stop,
                        "trigger_price": curr_px,
                        "internal_trigger_price": int_trig,
                    }

            if not breached_map:
                state["sentinel_last_check"] = {
                    "time": now_str,
                    "ny_time": hhmm_ny,
                    "checked": checked_count,
                    "triggered": 0,
                    "result": "Stops tácticos intactos" if checked_count > 0 else "Solo Core activo (sin stops ATR)",
                }
                self.store.save_state(state)
                return {
                    "ok": True,
                    "checked": checked_count,
                    "triggered": 0,
                    "orders_count": 0,
                    "message": "Centinela Intradía: todos los stops intactos.",
                }

            # Al menos un stop táctico fue vulnerado: registrar, cerrar tramo táctico y notificar 🔴
            triggered_list = list(breached_map.values())
            for b_item in triggered_list:
                self.store.append_log(
                    f"CENTINELA INTRADÍA: Stop Loss alcanzado en {b_item['broker_symbol']} ({b_item['motor']}) "
                    f"@ ${b_item['trigger_price']:.2f} (Stop: ${b_item['stop_price']:.2f}). Ejecutando salida protectora.",
                    "WARN",
                )

            post_targets = self._build_post_stop_targets(positions, breached_map)
            stop_reason = f"{trigger_source}: Stop Loss ATR ejecutado en " + ", ".join(
                f"{x['broker_symbol']} ({x['motor']} @ ${x['trigger_price']:.2f})" for x in triggered_list
            )
            ok, orders, msg = broker.execute_target_weights(
                post_targets,
                reason_summary=stop_reason,
                bypass_dd_guard_for_stop_exit=True,
            )

            state_after = self.store.get_state()
            self._dispatch_rejected_order_alerts(state_after)
            self._reconcile_tactical_trades_with_positions(state_after)
            hist_stops = list(state_after.get("intraday_stops_triggered", [])) + triggered_list
            state_after["intraday_stops_triggered"] = hist_stops[-30:]
            state_after["sentinel_last_check"] = {
                "time": now_str,
                "ny_time": hhmm_ny,
                "checked": checked_count,
                "triggered": len(triggered_list),
                "result": f"Stop ejecutado ({', '.join(x['broker_symbol'] for x in triggered_list)})",
            }
            self.store.save_state(state_after)

            self._dispatch_closed_trade_alerts(orders, state_after)
            try:
                self._evaluate_live_engine(refresh_remote=False)
            except Exception:
                pass

            return {
                "ok": ok,
                "checked": checked_count,
                "triggered": len(triggered_list),
                "orders_count": len(orders),
                "breached": triggered_list,
                "message": msg,
            }

    def get_sentinel_status(self, cfg: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
        """Construye telemetría en vivo del Reloj 2 (Centinela Intradía) para la interfaz web."""
        enabled = bool(cfg.get("intraday_sentinel_enabled", True))
        interval = max(1, int(cfg.get("sentinel_interval_minutes", 15)))
        start_ny = str(cfg.get("sentinel_start_ny", "09:45"))
        end_ny = str(cfg.get("sentinel_end_ny", "15:40"))

        try:
            now_ny = datetime.now(ZoneInfo("America/New_York"))
        except Exception:
            now_ny = datetime.now()
        today_ny_str = now_ny.strftime("%Y-%m-%d")

        in_win, win_desc = self.is_sentinel_window_now(now_ny, start_ny=start_ny, end_ny=end_ny)
        start_info = self.get_time_info(start_ny)
        end_info = self.get_time_info(end_ny)
        madrid_start = start_info["schedule_time_madrid"].split(" ")[0]
        madrid_end = end_info["schedule_time_madrid"]

        positions = state.get("positions", [])
        protected = sum(1 for p in positions if self._resolve_position_stop(p)[1] > 0.0)
        stops_today = [x for x in state.get("intraday_stops_triggered", []) if str(x.get("date", "")) == today_ny_str]

        return {
            "enabled": enabled,
            "interval_minutes": interval,
            "window_ny": f"{start_ny}–{end_ny} NY",
            "window_madrid": f"{madrid_start}–{madrid_end}",
            "in_window": in_win and enabled,
            "status_desc": win_desc if enabled else "Centinela Intradía desactivado manualmente.",
            "protected_positions": protected,
            "stops_triggered_today": len(stops_today),
            "last_check": state.get("sentinel_last_check", {}),
        }

    def run_scan_and_sync(
        self, trigger_source: str = "Manual desde Web", simulate_motor: str | None = None
    ) -> dict[str, Any]:
        """Ejecuta el ciclo de escaneo de mercado protegido por conciliación previa."""
        with self._scan_lock:
            # 1. Conciliación previa de integridad: la verdad del bróker manda
            self.reconcile_state_with_broker()

            cfg = self.store.get_config()
            try:
                now_ny = datetime.now(ZoneInfo("America/New_York"))
            except Exception:
                now_ny = datetime.now()

            is_closed, closed_reason = self.get_market_session_status(now_ny)
            if is_closed and simulate_motor is None:
                return self._handle_closed_market_scan(trigger_source, closed_reason)

            pulse = self.refresh_market_pulse()
            targets = self.compute_target_portfolio(simulate_motor=simulate_motor)
            exec_mode = cfg.get("execution_mode", "AUTO_100")

            if exec_mode == "COPILOT_CONFIRM":
                return self._handle_copilot_proposal(trigger_source, targets)

            # Modo 100% Automático
            broker = self._get_broker()
            ok, orders, msg = broker.execute_target_weights(targets, reason_summary=trigger_source)
            state_after = self.store.get_state()
            self._dispatch_rejected_order_alerts(state_after)
            self._reconcile_tactical_trades_with_positions(state_after)

            # Despacho de alertas individuales de operaciones cerradas (🟢 / 🔴)
            self._dispatch_closed_trade_alerts(orders, state_after)

            # Despacho de notificación
            is_scheduled = "Reloj Automático" in trigger_source
            if orders or is_scheduled:
                direct_reason = None
                if not ok and not orders:
                    direct_reason = (
                        f"ERROR OPERATIVO EN BROKER ({msg}). "
                        "La operativa no pudo ejecutarse; revisa IB Gateway / 2FA en IBKR Mobile."
                    )
                elif not orders:
                    live_scan = getattr(self, "live_scan_cache", None) or {}
                    acct = state_after.get("account", {})
                    cash_pct = round(
                        (float(acct.get("cash_usd", 0.0)) / max(1.0, float(acct.get("total_equity_usd", 1.0)))) * 100.0,
                        1,
                    )
                    tactical_info = getattr(self, "tactical_status_cache", None) or {}
                    direct_reason = self._explain_no_trade_reason(
                        regime=live_scan.get("regime", ""),
                        pos=state_after.get("positions", []),
                        cash_pct=cash_pct,
                        open_tactical=tactical_info.get("open_trades") or [],
                    )

                full_msg = self._build_notification_message(
                    trigger_source, orders, pulse, state_after, direct_reason=direct_reason
                )
                self._send_mobile_alert(full_msg)
            elif not ok:
                self._send_mobile_alert(
                    f"<b>ERROR OPERATIVO EN BROKER ({html.escape(trigger_source)})</b>\n{html.escape(msg)}"
                )

            return {"ok": ok, "mode": "AUTO_100", "orders_count": len(orders), "message": msg}

    def approve_pending(self) -> dict[str, Any]:
        """Aprueba y ejecuta una propuesta pendiente en modo Copiloto."""
        state = self.store.get_state()
        pending = state.get("pending_confirmations", [])
        if not pending:
            return {"ok": False, "message": "No hay ordenes pendientes de confirmacion."}
        prop = pending[0]
        state["pending_confirmations"] = []
        self.store.save_state(state)

        broker = self._get_broker()
        ok, orders, msg = broker.execute_target_weights(
            prop["targets"], reason_summary=f"Aprobado en Copiloto ({prop['trigger_source']})"
        )
        pulse = self.refresh_market_pulse()
        state_after = self.store.get_state()
        self._dispatch_rejected_order_alerts(state_after)
        self._reconcile_tactical_trades_with_positions(state_after)
        if orders:
            self._dispatch_closed_trade_alerts(orders, state_after)
            full_msg = self._build_notification_message(
                f"Aprobado en Copiloto ({prop['trigger_source']})", orders, pulse, state_after
            )
            self._send_mobile_alert(full_msg)
        elif not ok:
            self._send_mobile_alert(
                f"<b>ERROR AL EJECUTAR PROPUESTA ({html.escape(prop['trigger_source'])})</b>\n{html.escape(msg)}"
            )

        return {"ok": ok, "orders_count": len(orders), "message": msg}

    def reject_pending(self) -> dict[str, Any]:
        """Descarta la propuesta de órdenes en modo Copiloto."""
        state = self.store.get_state()
        state["pending_confirmations"] = []
        self.store.save_state(state)
        msg = "Propuesta de ordenes descartada por el usuario."
        self.store.append_log(msg, "WARN")
        return {"ok": True, "message": msg}

    def get_full_status(self, force_pulse: bool = False) -> dict[str, Any]:
        """Devuelve el estado consolidado para pintar el Centro de Mando Web y Móvil."""
        now_ts = time.time()
        # Refrescar cotizaciones reales de Yahoo Finance si expiró el TTL de 60s o se fuerza explícitamente
        if force_pulse or (now_ts - self._last_pulse_time > 60.0):
            if self._pulse_lock.acquire(blocking=False):
                try:
                    self.refresh_market_pulse()
                    self._last_pulse_time = time.time()
                except Exception:
                    pass
                finally:
                    self._pulse_lock.release()

        cfg = self.store.get_config()
        public_cfg = self.store.get_public_config()
        broker = self._get_broker()
        try:
            conn_ok, conn_msg = broker.test_connection()
        except Exception as exc:
            conn_ok = False
            conn_msg = f"Desconectado de {broker.broker_label}: {str(exc).strip() or type(exc).__name__}"

        if conn_ok:
            try:
                state = broker.get_portfolio_snapshot()
            except Exception:
                state = self.store.get_state()
        else:
            state = self.store.get_state()
        self._reconcile_tactical_trades_with_positions(state)
        t_info = self.get_time_info(cfg.get("schedule_time_ny", "15:55"))

        return {
            "app_version": __version__,
            "server_time": t_info["madrid_time"],
            "ny_time": t_info["ny_time"],
            "schedule_time_ny": t_info["schedule_time_ny"],
            "schedule_time_madrid": t_info["schedule_time_madrid"],
            "is_market_open": t_info.get("is_market_open", False),
            "market_status_desc": t_info.get("market_status_desc", ""),
            "time_info": t_info,
            "market_pulse": self.market_pulse_cache,
            "config": public_cfg,
            "broker_connection": {"ok": conn_ok, "message": conn_msg},
            "state": state,
            "live_scan": self.live_scan_cache or self.summary_data.get("live_scan", {}),
            "tactical": self.tactical_status_cache,
            "sentinel": self.get_sentinel_status(cfg, state),
        }

    def _action_toggle_bot(self, _payload: dict[str, Any]) -> dict[str, Any]:
        cfg = self.store.get_config()
        new_running = not cfg.get("bot_running", True)
        self.store.update_config({"bot_running": new_running})
        status_txt = "BOT INICIADO (Vigilancia horaria activa)" if new_running else "BOT PAUSADO por el usuario"
        self.store.append_log(status_txt, "INFO" if new_running else "WARN")
        self._send_mobile_alert(f"<b>Aegis-Quant:</b> {status_txt}")
        return {"ok": True, "message": status_txt}

    def _action_scan_now(self, payload: dict[str, Any]) -> dict[str, Any]:
        sim_motor = payload.get("simulate_motor")
        return self.run_scan_and_sync(
            trigger_source=("Escaneo Manual desde Web" if not sim_motor else f"Simulacion Motor {sim_motor}"),
            simulate_motor=sim_motor,
        )

    def _action_panic_close_all(self) -> dict[str, Any]:
        broker = self._get_broker()
        ok, msg = broker.close_all_positions("Boton de Panico pulsado desde el Centro de Mando Web")
        state = self.store.get_state()
        if state.get("pending_confirmations"):
            state["pending_confirmations"] = []
            self.store.save_state(state)

        # Enviar alertas de operaciones cerradas
        closed_orders = [
            o
            for o in state.get("orders_history", [])[:10]
            if o.get("is_closed_trade") and o.get("side") == "LIQUIDATE_ALL"
        ]
        if closed_orders:
            now_day = datetime.now().strftime("%Y-%m-%d")
            fx_rate = ECBExchangeRateProvider(self.store.data_dir, allow_network=False).get_eur_usd_rate(now_day)
            total_eq = float(state.get("account", {}).get("total_equity_usd", 10000.0))
            for co in closed_orders:
                self._send_mobile_alert(self._build_closed_trade_notification(co, total_eq, fx_rate))

        self._send_mobile_alert(f"<b>ALERTA DE CIERRE TOTAL AEGIS-QUANT</b>\n{msg}")
        return {"ok": ok, "message": msg}

    def _action_reset_account(self) -> dict[str, Any]:
        cfg = self.store.get_config()
        if cfg.get("environment") == "LIVE_REAL":
            msg = "Acción bloqueada: No se puede reiniciar saldo en entorno Real (LIVE_REAL)."
            self.store.append_log(msg, "WARN")
            return {"ok": False, "message": msg}

        cap = float(cfg.get("allocated_capital_usd", 10000.0))
        fresh = self.store._default_state()
        fresh["account"]["initial_capital"] = cap
        fresh["account"]["cash_usd"] = cap
        fresh["account"]["total_equity_usd"] = cap
        fresh["account"]["total_equity_eur"] = cap
        fresh["account"]["peak_equity_usd"] = cap
        fresh["account"]["realized_pnl_usd"] = 0.0
        fresh["account"]["unrealized_pnl_usd"] = 0.0
        fresh["account"]["total_return_pct"] = 0.0
        fresh["account"]["current_dd_pct"] = 0.0
        fresh["account"]["ibkr_account_id"] = ""
        today_date = datetime.now().strftime("%Y-%m-%d")
        fresh["logs"].insert(
            0,
            {
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "level": "INFO",
                "msg": f"Cuenta Paper Trading reiniciada a ${cap:,.2f} en efectivo. Época táctica fijada en {today_date}.",
            },
        )
        self.store.save_state(fresh)
        self.store.update_config({"env_epoch_date": today_date})
        self.reset_tactical_cache_for_env_switch("PAPER")
        return {"ok": True, "message": f"Cuenta Paper Trading reiniciada a ${cap:,.2f} (Época: {today_date})."}

    def _action_test_signal(self) -> dict[str, Any]:
        cfg = self.store.get_config()
        notifier = MultiChannelNotifier(cfg)
        ok, msg = notifier.signal.send_message(
            "Aegis-Quant Signal Alert: Connection verified successfully. Real-time trading updates active."
        )
        self.store.append_log(f"Signal notification test: {msg}", "SUCCESS" if ok else "WARN")
        return {"ok": ok, "message": msg}

    def _action_test_telegram(self) -> dict[str, Any]:
        cfg = self.store.get_config()
        notifier = MultiChannelNotifier(cfg)
        thread_info = f" (Hilo Topic: {notifier.telegram.thread_id})" if notifier.telegram.thread_id else ""
        ok, msg = notifier.telegram.send_message(
            f"<b>Aegis-Quant</b>: Prueba de conexión con Telegram completada con éxito{thread_info}.\n"
            "• Alertas operativas, escaneos y auditoría IA listas para emitirse en este canal."
        )
        self.store.append_log(f"Telegram notification test: {msg}", "SUCCESS" if ok else "WARN")
        return {"ok": ok, "message": msg}

    def _action_test_notification(self) -> dict[str, Any]:
        cfg = self.store.get_config()
        notifier = MultiChannelNotifier(cfg)
        pulse = self.refresh_market_pulse()
        state = self.store.get_state()
        sample_msg = self._build_notification_message("Prueba de Notificación Móvil", [], pulse, state)
        ok, msg = notifier.notify(sample_msg)
        self.store.append_log(
            f"Mobile notification test ({notifier.active_channel}): {msg}", "SUCCESS" if ok else "WARN"
        )
        return {"ok": ok, "message": msg}

    def _action_test_ibkr_connection(self, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = self.store.get_config()
        req_mode = str(payload.get("ibkr_mode") or "").upper()
        if req_mode not in ("PAPER", "LIVE_REAL"):
            req_mode = "LIVE_REAL" if str(cfg.get("broker_provider", "")).upper() == "IBKR_LIVE" else "PAPER"
        adapter = IBKRBrokerAdapter(self.store, self.latest_prices, mode=req_mode)
        ok, msg = adapter.test_connection()
        self.store.append_log(f"Diagnóstico IBKR ({adapter.broker_label}): {msg}", "SUCCESS" if ok else "WARN")
        return {"ok": ok, "message": msg}

    def _action_test_ibkr_contracts(self, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = self.store.get_config()
        req_mode = str(payload.get("ibkr_mode") or "").upper()
        if req_mode not in ("PAPER", "LIVE_REAL"):
            req_mode = "LIVE_REAL" if str(cfg.get("broker_provider", "")).upper() == "IBKR_LIVE" else "PAPER"
        adapter = IBKRBrokerAdapter(self.store, self.latest_prices, mode=req_mode)
        return adapter.verify_ucits_contracts()

    def handle_action(self, action_payload: dict[str, Any]) -> dict[str, Any]:
        """Procesa cualquier acción interactiva enviada desde la Web o Móvil mediante despacho limpio."""
        action = action_payload.get("action", "")
        dispatch = {
            "TOGGLE_BOT": self._action_toggle_bot,
            "SCAN_NOW": self._action_scan_now,
            "RUN_SENTINEL_NOW": lambda _: self.run_intraday_stop_sentinel(trigger_source="Chequeo Manual Centinela"),
            "APPROVE_PENDING": lambda _: self.approve_pending(),
            "REJECT_PENDING": lambda _: self.reject_pending(),
            "PANIC_CLOSE_ALL": lambda _: self._action_panic_close_all(),
            "RESET_ACCOUNT": lambda _: self._action_reset_account(),
            "TEST_SIGNAL": lambda _: self._action_test_signal(),
            "TEST_TELEGRAM": lambda _: self._action_test_telegram(),
            "TEST_NOTIFICATION": lambda _: self._action_test_notification(),
            "TEST_IBKR_CONNECTION": self._action_test_ibkr_connection,
            "TEST_IBKR_CONTRACTS": self._action_test_ibkr_contracts,
            "RECONCILE_NOW": lambda _: self.reconcile_state_with_broker(),
            "DISMISS_REJECTED": lambda _: self._action_dismiss_rejected(),
        }
        handler = dispatch.get(action)
        if not handler:
            return {"ok": False, "message": f"Unknown action: {action}"}
        return handler(action_payload)

    def _action_dismiss_rejected(self) -> dict[str, Any]:
        state = self.store.get_state()
        state.pop("last_rejected_orders", None)
        self.store.save_state(state)
        return {"ok": True, "message": "Aviso de orden rechazada descartado."}

    def _send_mobile_alert(self, text: str) -> None:
        """Envía el mensaje formateado a través de los canales móviles activos."""
        cfg = self.store.get_config()
        notifier = MultiChannelNotifier(cfg)
        ok, msg = notifier.notify(text)
        self.store.append_log(f"Alerta móvil: {msg}", "INFO" if ok else "WARN")
