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

import json
import os
import threading
import time
import urllib.request
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from aegis_quant.data.market_repository import MarketDataRepository
from aegis_quant.indicators.quant_feature_engine import QuantFeatureEngine
from aegis_quant.live.broker_adapter import (
    BaseBrokerAdapter,
    LocalPaperBrokerAdapter,
)
from aegis_quant.live.config_store import BotConfigStore
from aegis_quant.live.ibkr_adapter import IBKRBrokerAdapter
from aegis_quant.live.notifier_service import MultiChannelNotifier
from aegis_quant.live.order_manager import IdempotentOrderManager
from aegis_quant.live.reconciliation_service import StateReconciliationService
from aegis_quant.models.market_models import MarketBar
from aegis_quant.portfolio.aegis_engine import AegisPortfolioEngine
from aegis_quant.tax.spanish_tax_engine import ECBExchangeRateProvider, map_to_ucits_metadata


def _calc_easter(year: int) -> date:
    """Calcula el domingo de Pascua usando el algoritmo anónimo de Meeus/Jones/Butcher."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _format_currency_signal(amount: float, is_pnl: bool = False, currency: str = "$") -> str:
    """
    Formatea importes monetarios para notificaciones de Signal y pasarelas móviles:
      - Sin separador de miles (cifra continua sin espacios ni comas, ej: '8495.12').
      - Separador decimal: punto '.' estricto con 2 decimales.
      - Símbolo de moneda: ubicado al final con espacio ('8495.12 $').
        Evita que pasarelas como CallMeBot/signal-cli evalúen '$8' o '$1' como
        variables de entorno de shell y borren el dígito del millar antes de la coma.
    """
    formatted = f"{abs(amount):.2f}"
    if is_pnl:
        sign = "+" if amount > 0 else ("-" if amount < 0 else "")
        return f"{sign}{formatted} {currency}".strip()
    sign = "-" if amount < 0 else ""
    return f"{sign}{formatted} {currency}".strip()


def get_nyse_holidays(year: int) -> dict[date, str]:
    """Calcula los festivos oficiales de la Bolsa de Nueva York (NYSE/Nasdaq) para un año dado."""
    import datetime as _dt

    holidays: dict[date, str] = {}

    def add_observed(d: date, name: str) -> None:
        if d.weekday() == 5:
            holidays[d - _dt.timedelta(days=1)] = f"{name} (Observado)"
        elif d.weekday() == 6:
            holidays[d + _dt.timedelta(days=1)] = f"{name} (Observado)"
        else:
            holidays[d] = name

    # 1. Año Nuevo
    nyd = date(year, 1, 1)
    if nyd.weekday() == 6:
        holidays[date(year, 1, 2)] = "Año Nuevo (Observado)"
    elif nyd.weekday() < 5:
        holidays[nyd] = "Año Nuevo"

    # 2. Martin Luther King Jr. (3er lunes de enero)
    first_mon_jan = 1 + (7 - date(year, 1, 1).weekday()) % 7
    if date(year, 1, 1).weekday() == 0:
        first_mon_jan = 1
    holidays[date(year, 1, first_mon_jan + 14)] = "Martin Luther King Jr. Day"

    # 3. Presidents' Day / Washington (3er lunes de febrero)
    first_mon_feb = 1 + (7 - date(year, 2, 1).weekday()) % 7
    if date(year, 2, 1).weekday() == 0:
        first_mon_feb = 1
    holidays[date(year, 2, first_mon_feb + 14)] = "Presidents' Day (Washington)"

    # 4. Viernes Santo (Good Friday: 2 días antes de Pascua)
    easter = _calc_easter(year)
    holidays[easter - _dt.timedelta(days=2)] = "Viernes Santo (Good Friday)"

    # 5. Memorial Day (último lunes de mayo)
    last_day_may = date(year, 5, 31)
    last_mon_may = 31 - (last_day_may.weekday() % 7)
    holidays[date(year, 5, last_mon_may)] = "Memorial Day"

    # 6. Juneteenth (19 de junio)
    add_observed(date(year, 6, 19), "Juneteenth")

    # 7. Día de la Independencia (4 de julio)
    add_observed(date(year, 7, 4), "Día de la Independencia (4 de Julio)")

    # 8. Labor Day (primer lunes de septiembre)
    first_mon_sep = 1 + (7 - date(year, 9, 1).weekday()) % 7
    if date(year, 9, 1).weekday() == 0:
        first_mon_sep = 1
    holidays[date(year, 9, first_mon_sep)] = "Labor Day"

    # 9. Acción de Gracias (4º jueves de noviembre)
    first_thu_nov = 1 + (3 - date(year, 11, 1).weekday()) % 7
    holidays[date(year, 11, first_thu_nov + 21)] = "Acción de Gracias (Thanksgiving)"

    # 10. Navidad (25 de diciembre)
    add_observed(date(year, 12, 25), "Navidad")

    return holidays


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

        # Precios de mercado actuales y estado dinámico de motores tácticos M1-M5
        self.latest_prices: dict[str, float] = {}
        self.market_pulse_cache: dict[str, Any] = {}
        self.live_scan_cache: dict[str, Any] = dict(summary_data.get("live_scan", {}))
        self.tactical_status_cache: dict[str, Any] = {}
        self._last_pulse_time: float = time.time() if enable_network_init else 0.0
        self._pulse_lock = threading.Lock()

        for asset in self.live_scan_cache.get("assets", []):
            self.latest_prices[asset["symbol"]] = float(asset["close"])

        # Intentar refresco inicial de mercado y evaluación inicial desde caché local
        if enable_network_init:
            self.refresh_market_pulse()
        try:
            self._evaluate_live_engine(refresh_remote=False)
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
        return {
            "ok": True,
            "message": res.summary_message,
            "in_sync": res.in_sync,
            "action_taken": res.action_taken,
            "discrepancies_count": len(res.discrepancies),
            "summary": res.summary_message,
        }

    # -------------------------------------------------------------------------
    # GESTIÓN HORARIA Y DESFASE DST (ESPAÑA VS WALL STREET)
    # -------------------------------------------------------------------------

    @staticmethod
    def get_time_info(target_ny_time: str = "15:55") -> dict[str, Any]:
        """
        Calcula metadatos horarios sincronizados entre Wall Street (New York) y España (Madrid).
        Detecta y solventa automáticamente los desfases estacionales de cambio de hora (DST).
        """
        try:
            now_ny = datetime.now(ZoneInfo("America/New_York"))
            now_madrid = datetime.now(ZoneInfo("Europe/Madrid"))
        except Exception:
            now_ny = datetime.now()
            now_madrid = datetime.now()

        try:
            ny_h, ny_m = map(int, target_ny_time.split(":"))
            today_ny = now_ny.date()
            sched_dt_ny = datetime(
                today_ny.year,
                today_ny.month,
                today_ny.day,
                ny_h,
                ny_m,
                tzinfo=ZoneInfo("America/New_York"),
            )
            sched_dt_madrid = sched_dt_ny.astimezone(ZoneInfo("Europe/Madrid"))
            madrid_scheduled_hhmm = sched_dt_madrid.strftime("%H:%M")
            madrid_tz_abbr = sched_dt_madrid.strftime("%Z")
        except Exception:
            madrid_scheduled_hhmm = "21:55"
            madrid_tz_abbr = "CET"

        # Cálculo de diferencia de husos horarios
        offset_ny = now_ny.utcoffset().total_seconds() / 3600.0 if now_ny.utcoffset() else -5.0
        offset_madrid = now_madrid.utcoffset().total_seconds() / 3600.0 if now_madrid.utcoffset() else 1.0
        diff_hours = int(round(offset_madrid - offset_ny))
        is_dst_mismatch = diff_hours != 6

        is_open, market_status_desc = LiveBotController.is_market_open_now(now_ny)

        return {
            "ny_time": now_ny.strftime("%Y-%m-%d %H:%M:%S %Z"),
            "madrid_time": now_madrid.strftime("%Y-%m-%d %H:%M:%S %Z"),
            "schedule_time_ny": f"{target_ny_time} {now_ny.strftime('%Z')}",
            "schedule_time_madrid": f"{madrid_scheduled_hhmm} {madrid_tz_abbr}",
            "time_diff_hours": diff_hours,
            "is_dst_mismatch": is_dst_mismatch,
            "is_market_open": is_open,
            "market_status_desc": market_status_desc,
            "mismatch_notice": (
                f"Desfase estacional activo ({diff_hours}h de diferencia en vez de 6h). "
                f"Wall Street cierra hoy a las {madrid_scheduled_hhmm} {madrid_tz_abbr} en España."
                if is_dst_mismatch
                else ""
            ),
        }

    @staticmethod
    def is_market_open_now(now_ny: datetime | None = None) -> tuple[bool, str]:
        """
        Determina con precisión al minuto si la sesión regular de Wall Street (NYSE/Nasdaq)
        está actualmente abierta:
        - Lunes a viernes
        - No es festivo oficial NYSE
        - Entre las 09:30:00 y las 16:00:00 hora de Nueva York (America/New_York).
        """
        if now_ny is None:
            try:
                now_ny = datetime.now(ZoneInfo("America/New_York"))
            except Exception:
                now_ny = datetime.now()

        today_date = now_ny.date() if isinstance(now_ny, datetime) else now_ny
        weekday = today_date.weekday()

        if weekday == 5:
            return False, "Mercado cerrado: Fin de semana (Sábado). Wall Street inactivo."
        if weekday == 6:
            return False, "Mercado cerrado: Fin de semana (Domingo). Wall Street inactivo."

        holidays = get_nyse_holidays(today_date.year)
        if today_date in holidays:
            return False, f"Mercado cerrado: Festivo oficial en Wall Street ({holidays[today_date]})."

        if isinstance(now_ny, datetime):
            hhmm = now_ny.hour * 60 + now_ny.minute
            open_mm = 9 * 60 + 30  # 09:30 ET
            close_mm = 16 * 60  # 16:00 ET
            if hhmm < open_mm:
                return False, "Mercado cerrado: Pre-apertura (abre a las 09:30 NY)."
            if hhmm >= close_mm:
                return False, "Mercado cerrado: Fuera de sesión regular (cerró a las 16:00 NY)."

        return True, "Mercado abierto: Sesión regular activa en Wall Street."

    @staticmethod
    def get_market_session_status(now_ny: datetime | None = None) -> tuple[bool, str]:
        """
        Devuelve (is_closed: bool, reason: str).
        Determina si el mercado estadounidense (NYSE/Nasdaq) está cerrado hoy
        por fin de semana (sábado/domingo) o festivo oficial en Wall Street.
        """
        if now_ny is None:
            try:
                now_ny = datetime.now(ZoneInfo("America/New_York"))
            except Exception:
                now_ny = datetime.now()

        today_date = now_ny.date() if isinstance(now_ny, datetime) else now_ny
        weekday = today_date.weekday()

        if weekday == 5:
            return True, "Mercado cerrado: Fin de semana (Sábado). Wall Street inactivo."
        if weekday == 6:
            return True, "Mercado cerrado: Fin de semana (Domingo). Wall Street inactivo."

        holidays = get_nyse_holidays(today_date.year)
        if today_date in holidays:
            return True, f"Mercado cerrado: Festivo oficial en Wall Street ({holidays[today_date]})."

        return False, "Mercado abierto: Sesión de negociación activa."

    @staticmethod
    def _parse_hhmm_minutes(hhmm_str: str, default_mm: int) -> int:
        """Convierte 'HH:MM' a minutos desde medianoche con fallback seguro."""
        try:
            h, m = map(int, hhmm_str.strip().split(":"))
            return h * 60 + m
        except Exception:
            return default_mm

    @staticmethod
    def is_sentinel_window_now(
        now_ny: datetime | None = None,
        start_ny: str = "09:45",
        end_ny: str = "15:40",
    ) -> tuple[bool, str]:
        """
        Determina si el Reloj 2 (Centinela Silencioso de Riesgo Intradía) debe vigilar stops:
        - Lunes a viernes en sesión bursátil activa (no festivos NYSE).
        - Entre `start_ny` (09:45 NY, tras disipar el ruido de subasta de apertura 09:30–09:44)
          y `end_ny` (15:40 NY, cediendo el cierre al Reloj Principal de Alfa a las 15:55 NY).
        """
        if now_ny is None:
            try:
                now_ny = datetime.now(ZoneInfo("America/New_York"))
            except Exception:
                now_ny = datetime.now()

        is_closed, closed_reason = LiveBotController.get_market_session_status(now_ny)
        if is_closed:
            return False, closed_reason

        if not isinstance(now_ny, datetime):
            return False, "Fecha sin marca horaria para evaluación intradía."

        curr_mm = now_ny.hour * 60 + now_ny.minute
        start_mm = LiveBotController._parse_hhmm_minutes(start_ny, 9 * 60 + 45)
        end_mm = LiveBotController._parse_hhmm_minutes(end_ny, 15 * 60 + 40)

        if curr_mm < 9 * 60 + 30:
            return False, "Pre-apertura NY: Centinela en espera de sesión regular."
        if curr_mm < start_mm:
            return False, f"Filtro ruido de apertura activo (inicia a las {start_ny} NY)."
        if curr_mm > end_mm:
            if curr_mm < 16 * 60:
                return False, "Ventana cedida al Reloj Principal de Alfa (15:55 NY)."
            return False, "Sesión regular cerrada (>16:00 NY)."

        return True, f"Guardia intradía activa ({start_ny}–{end_ny} NY)."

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
        provider = str(cfg.get("broker_provider", "LOCAL_PAPER")).upper()
        if provider == "IBKR_PAPER":
            return IBKRBrokerAdapter(self.store, self.latest_prices, mode="PAPER")
        if provider == "IBKR_LIVE":
            return IBKRBrokerAdapter(self.store, self.latest_prices, mode="LIVE_REAL")
        return LocalPaperBrokerAdapter(self.store, self.latest_prices)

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
        self.live_scan_cache = live_res["live_scan"]
        self.tactical_status_cache = live_res["tactical"]
        return live_res["targets"]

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
    # CONSTRUCCIÓN DE NOTIFICACIONES MÓVILES ENRIQUECIDAS
    # -------------------------------------------------------------------------

    @staticmethod
    def _format_pulse_section(pulse: dict[str, Any]) -> list[str]:
        lines = ["", "📊 <b>PULSO DEL MERCADO HOY:</b>"]
        for sym in ["SPY", "QQQ"]:
            if sym in pulse:
                p = pulse[sym]
                chg = p.get("change_pct", 0.0)
                sign = "+" if chg >= 0 else ""
                lines.append(f"• <b>{sym}</b>: {_format_currency_signal(float(p['price']))} ({sign}{chg:.2f}%)")

        vix = pulse.get("VIX", {}).get("price")
        vix3m = pulse.get("VIX3M", {}).get("price")
        if vix and vix3m:
            vts_ratio = round(vix / vix3m, 3)
            vts_state = "Contango (Alcista)" if vts_ratio < 1.0 else "Backwardation (Pánico/Cobertura)"
            lines.append(f"• <b>VIX</b>: {vix:.2f} | <b>VIX3M</b>: {vix3m:.2f} | Ratio: {vts_ratio:.3f} ({vts_state})")
        return lines

    @staticmethod
    def _format_positions_section(positions: list[dict[str, Any]]) -> list[str]:
        lines = ["", "🎯 <b>POSICIONES ACTIVAS:</b>"]
        if positions:
            for pos in positions:
                sym = pos.get("broker_symbol", pos.get("internal_symbol"))
                w = float(pos.get("weight_pct", 0.0))
                mkt_val = float(pos.get("market_value_usd", 0.0))
                pnl = float(pos.get("unrealized_pnl_usd", 0.0))
                lines.append(
                    f"• {sym} ({w:.1f}%): {_format_currency_signal(mkt_val)} (P&L: {_format_currency_signal(pnl, is_pnl=True)})"
                )
        else:
            lines.append("• 100% en Efectivo / Sin posiciones abiertas.")
        return lines

    @staticmethod
    def _format_orders_section(orders: list[dict[str, Any]], direct_reason: str | None) -> list[str]:
        lines = []
        if orders:
            lines.append(f"⚡ <b>ÓRDENES EJECUTADAS HOY ({len(orders)}):</b>")
            for o in orders:
                notional = float(o.get("notional_usd", 0.0))
                lines.append(
                    f"- <b>{o['side']} {o['symbol']}</b>: {_format_currency_signal(notional)} ({o.get('motor', 'CORE')})"
                )
        else:
            reason_txt = direct_reason or "Sin rotación necesaria. Cartera alineada al régimen."
            lines.append(f"⚡ <b>OPERATIVA HOY:</b> {reason_txt}")
        return lines

    @staticmethod
    def _build_closed_trade_notification(
        order: dict[str, Any],
        total_equity: float,
        fx_rate: float,
    ) -> str:
        """Construye una notificación enriquecida con emoji 🟢/🔴 al cerrar una operación."""
        pnl_usd = float(order.get("realized_pnl_usd", 0.0))
        pnl_pct = float(order.get("realized_pnl_pct", 0.0))
        is_profit = pnl_usd >= 0.0
        emoji = "🟢" if is_profit else "🔴"
        status_header = "OPERACIÓN CERRADA EN BENEFICIO" if is_profit else "OPERACIÓN CERRADA CON STOP LOSS / PÉRDIDA"

        sym = order.get("symbol", "SPY")
        ucits_meta = map_to_ucits_metadata(sym)
        ucits_ticker = ucits_meta.get("primary_ucits", sym)
        isin = ucits_meta.get("isin", "")

        motor = order.get("motor", "TACTICAL")
        entry_px = float(order.get("entry_price", order.get("price", 0.0)))
        exit_px = float(order.get("exit_price", order.get("price", 0.0)))
        opened_at = str(order.get("opened_at", "N/D"))
        closed_at = str(order.get("closed_at", order.get("time", "N/D")))

        duration_days = 1
        try:
            d1 = datetime.strptime(opened_at[:10], "%Y-%m-%d")
            d2 = datetime.strptime(closed_at[:10], "%Y-%m-%d")
            duration_days = max(1, (d2 - d1).days)
        except Exception:
            pass

        pnl_eur = pnl_usd / fx_rate if fx_rate > 0 else pnl_usd
        pnl_str = f"+${pnl_usd:,.2f}" if pnl_usd >= 0 else f"-${abs(pnl_usd):,.2f}"
        pnl_eur_str = f"+{pnl_eur:,.2f} €" if pnl_eur >= 0 else f"-{abs(pnl_eur):,.2f} €"
        sign = "+" if pnl_usd >= 0 else ""
        reason = order.get("reason", "Cierre de posición por objetivo / rotación")

        lines = [
            f"{emoji} <b>{status_header}</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"• <b>Motor:</b> {motor}",
            f"• <b>Activo:</b> {sym} [{ucits_ticker} · {isin}]",
            f"• <b>Apertura:</b> {opened_at[:10]} @ ${entry_px:,.2f}",
            f"• <b>Cierre:</b>   {closed_at[:10]} @ ${exit_px:,.2f} ({duration_days} días de operativa)",
            "",
            "📊 <b>RESULTADO FINANCIERO:</b>",
            f"• <b>Rentabilidad:</b> {sign}{pnl_pct:.2f}%",
            f"• <b>Impacto Neto:</b> {pnl_str} ({pnl_eur_str} al cambio BCE)",
            f"• <b>Motivo de Salida:</b> {reason}",
            "",
            "💼 <b>ESTADO DE CARTERA:</b>",
            f"• Capital Total: {_format_currency_signal(total_equity)}",
            "• Destino: Capital liberado y reintegrado al balance",
        ]
        return "\n".join(lines)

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
        open_tactical = tactical_info.get("open_trades") or []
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

            # Despacho de alertas individuales de operaciones cerradas (🟢 / 🔴)
            self._dispatch_closed_trade_alerts(orders, state_after)

            # Despacho de notificación
            is_scheduled = "Reloj Automático" in trigger_source
            if orders or is_scheduled:
                direct_reason = None
                if not orders:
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
        if orders:
            self._dispatch_closed_trade_alerts(orders, state_after)
            full_msg = self._build_notification_message(
                f"Aprobado en Copiloto ({prop['trigger_source']})", orders, pulse, state_after
            )
            self._send_mobile_alert(full_msg)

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
        conn_ok, conn_msg = broker.test_connection()
        state = broker.get_portfolio_snapshot()
        t_info = self.get_time_info(cfg.get("schedule_time_ny", "15:55"))

        return {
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
        fresh["account"]["peak_equity_usd"] = cap
        fresh["logs"].insert(
            0,
            {
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "level": "INFO",
                "msg": f"Cuenta Paper Trading reiniciada a ${cap:,.2f} en efectivo.",
            },
        )
        self.store.save_state(fresh)
        return {"ok": True, "message": f"Cuenta Paper Trading reiniciada a ${cap:,.2f}."}

    def _action_test_signal(self) -> dict[str, Any]:
        cfg = self.store.get_config()
        notifier = MultiChannelNotifier(cfg)
        ok, msg = notifier.signal.send_message(
            "Aegis-Quant Signal Alert: Connection verified successfully. Real-time trading updates active."
        )
        self.store.append_log(f"Signal notification test: {msg}", "INFO" if ok else "WARN")
        return {"ok": ok, "message": msg}

    def _action_test_notification(self) -> dict[str, Any]:
        cfg = self.store.get_config()
        notifier = MultiChannelNotifier(cfg)
        pulse = self.refresh_market_pulse()
        state = self.store.get_state()
        sample_msg = self._build_notification_message("Prueba de Notificación Móvil", [], pulse, state)
        ok, msg = notifier.notify(sample_msg)
        self.store.append_log(f"Mobile notification test: {msg}", "INFO" if ok else "WARN")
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
            "TEST_NOTIFICATION": lambda _: self._action_test_notification(),
            "TEST_IBKR_CONNECTION": self._action_test_ibkr_connection,
            "TEST_IBKR_CONTRACTS": self._action_test_ibkr_contracts,
            "RECONCILE_NOW": lambda _: self.reconcile_state_with_broker(),
        }
        handler = dispatch.get(action)
        if not handler:
            return {"ok": False, "message": f"Unknown action: {action}"}
        return handler(action_payload)

    def _send_mobile_alert(self, text: str) -> None:
        """Envía el mensaje formateado a través de los canales móviles activos."""
        cfg = self.store.get_config()
        notifier = MultiChannelNotifier(cfg)
        ok, msg = notifier.notify(text)
        self.store.append_log(f"Alerta móvil: {msg}", "INFO" if ok else "WARN")
