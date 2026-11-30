"""
Adaptador Institucional para Interactive Brokers — IB Gateway / TWS API (aegis_quant/live/ibkr_adapter.py).

Conecta Aegis-Quant con Interactive Brokers Ireland (IBIE) tanto en Paper Trading (:4002)
como en Cuenta Real (:4001) a través del contenedor local ``deploy/ib-gateway`` (``ib_async``).

Características de Seguridad e Integridad:
  1. Cero credenciales en Python/Web/JSON: la autenticación reside exclusivamente en IB Gateway
     (``deploy/ib-gateway/.env.ibgateway`` con permisos 0600, fuera de Git).
  2. Candado cruzado Paper/Real: ``mode="PAPER"`` aborta de inmediato si detecta cualquier cuenta
     real ``U...`` (exige prefijo ``DU...`` / ``DF...``), y ``mode="LIVE_REAL"`` bloquea cuentas Paper.
  3. Calificación unívoca por ISIN + divisa ``EUR`` (Tradegate ``TGATE`` con fallback ``SMART``/``IBIS``)
     para cumplir normativa europea MiFID II / PRIIPs y trazabilidad fiscal AEAT (FIFO + Regla 2 Meses).
  4. Doble Oráculo EUR (IBKR + Yahoo Finance EUR) con guardia de divergencia máxima (1.5%), órdenes
     ``LimitOrder`` (``DAY``) con collar protector (8 bps por defecto), acciones enteras (``floor``),
     ejecución ``SELL`` antes que ``BUY`` y reserva para comisión IBKR Tiered en cuentas Cash.
  5. Traducción automática de ``M3_BEAR_SHORT`` a compra ``LONG`` del ETF inverso UCITS ``DXS3``
     (``LU0322251520``, -1x S&P 500) apto para cuentas Cash sin margen.
"""

from __future__ import annotations

import asyncio
import json
import math
import socket
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

try:
    import ib_async  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - fallback defensivo si el entorno no tiene ib_async
    ib_async = None  # type: ignore[assignment]

from aegis_quant.live.broker_adapter import BaseBrokerAdapter
from aegis_quant.live.config_store import BotConfigStore
from aegis_quant.live.order_manager import IdempotentOrderManager
from aegis_quant.tax.spanish_tax_engine import ECBExchangeRateProvider

IBKR_UNSET_DOUBLE_THRESHOLD = 1e9


@dataclass(frozen=True)
class UcitsInstrumentSpec:
    """Especificación verificada de un ETF/ETC europeo UCITS cotizado en EUR."""

    internal_symbol: str
    broker_symbol: str
    isin: str
    yahoo_eur_ticker: str
    issuer: str
    fallback_eur_price: float


# Universo europeo UCITS / ETC de bajo precio unitario optimizado para cuentas Cash en EUR
IBKR_UCITS_EXECUTION_MAP: dict[str, UcitsInstrumentSpec] = {
    "SPY": UcitsInstrumentSpec(
        internal_symbol="SPY",
        broker_symbol="SPYL",
        isin="IE000XZSV718",
        yahoo_eur_ticker="SPYL.DE",
        issuer="SPDR S&P 500 UCITS ETF (Acc)",
        fallback_eur_price=16.88,
    ),
    "QQQ": UcitsInstrumentSpec(
        internal_symbol="QQQ",
        broker_symbol="XNAS",
        isin="IE00BMFKG444",
        yahoo_eur_ticker="XNAS.DE",
        issuer="Xtrackers Nasdaq 100 UCITS ETF 1C (Acc)",
        fallback_eur_price=59.19,
    ),
    "GLD": UcitsInstrumentSpec(
        internal_symbol="GLD",
        broker_symbol="PPFB",
        isin="IE00B4ND3602",
        yahoo_eur_ticker="PPFB.DE",
        issuer="iShares Physical Gold ETC",
        fallback_eur_price=68.70,
    ),
    "TLT": UcitsInstrumentSpec(
        internal_symbol="TLT",
        broker_symbol="SXRC",
        isin="IE00BFM6TC58",
        yahoo_eur_ticker="SXRC.MU",
        issuer="iShares $ Treasury Bond 20+yr UCITS ETF (Acc)",
        fallback_eur_price=3.95,
    ),
    "USO": UcitsInstrumentSpec(
        internal_symbol="USO",
        broker_symbol="OD7F",
        isin="GB00B15KXV33",
        yahoo_eur_ticker="CRUDP.PA",
        issuer="WisdomTree WTI Crude Oil ETC",
        fallback_eur_price=15.10,
    ),
    "ZS": UcitsInstrumentSpec(
        internal_symbol="ZS",
        broker_symbol="OD7Z",
        isin="GB00B15KY542",
        yahoo_eur_ticker="GB00B15KY542.SG",
        issuer="WisdomTree Soybeans ETC",
        fallback_eur_price=25.95,
    ),
    "BTC": UcitsInstrumentSpec(
        internal_symbol="BTC",
        broker_symbol="BTCE",
        isin="DE000A27Z304",
        yahoo_eur_ticker="BTCE.DE",
        issuer="ETC Group Physical Bitcoin",
        fallback_eur_price=50.0,
    ),
    "SHORT_INVERSE": UcitsInstrumentSpec(
        internal_symbol="SPY",
        broker_symbol="DXS3",
        isin="LU0322251520",
        yahoo_eur_ticker="DXS3.DE",
        issuer="Xtrackers S&P 500 Inverse Daily Swap UCITS ETF (-1x)",
        fallback_eur_price=5.05,
    ),
}

# Mapeo inverso (ticker o ISIN en custodia IBKR -> símbolo interno del motor)
REVERSE_CUSTODY_TO_INTERNAL: dict[str, str] = {
    # S&P 500 UCITS
    "SPYL": "SPY",
    "SP5A": "SPY",
    "SXR8": "SPY",
    "CSPX": "SPY",
    "VUAA": "SPY",
    "IE000XZSV718": "SPY",
    "IE00B5BMR087": "SPY",
    # Nasdaq-100 UCITS
    "XNAS": "QQQ",
    "EQQQ": "QQQ",
    "SXRV": "QQQ",
    "IE00BMFKG444": "QQQ",
    "IE0032077012": "QQQ",
    # Oro Físico ETC
    "PPFB": "GLD",
    "EGLN": "GLD",
    "SGLN": "GLD",
    "4GLD": "GLD",
    "SGLD": "GLD",
    "8PSG": "GLD",
    "IE00B4ND3602": "GLD",
    "DE000A0S9GB0": "GLD",
    "IE00B579F325": "GLD",
    # Treasury 20+yr UCITS
    "SXRC": "TLT",
    "IUSV": "TLT",
    "DTLA": "TLT",
    "IBTL": "TLT",
    "IE00BFM6TC58": "TLT",
    # Petróleo WTI ETC
    "OD7F": "USO",
    "CRUDP": "USO",
    "CRUD": "USO",
    "GB00B15KXV33": "USO",
    # Soja Agrícola ETC
    "OD7Z": "ZS",
    "OD7Q": "ZS",
    "SOYB": "ZS",
    "GB00B15KY542": "ZS",
    # Bitcoin Físico ETP
    "21BC": "BTC",
    "BTCE": "BTC",
    "CH1199067054": "BTC",
    "DE000A27Z304": "BTC",
    # Inverso S&P 500 (-1x) para M3_BEAR_SHORT en cuenta Cash
    "DXS3": "DXS3",
    "DBPG": "DXS3",
    "XSPS": "DXS3",
    "LU0322251520": "DXS3",
}


def _tcp_port_open(host: str, port: int, timeout: float = 0.8) -> bool:
    """Comprueba en milisegundos si el socket local de IB Gateway está escuchando."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


_THREAD_LOCAL = threading.local()


def _ensure_thread_event_loop() -> asyncio.AbstractEventLoop:
    """Garantiza un event loop asyncio válido en hilos worker sin emitir DeprecationWarning en Python 3.12+."""
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        pass
    loop: asyncio.AbstractEventLoop | None = getattr(_THREAD_LOCAL, "loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        _THREAD_LOCAL.loop = loop
    return loop


def _is_valid_price(val: Any) -> bool:
    """Filtra centinelas inválidos de IBKR (None, NaN, <= 0, -1, DBL_MAX)."""
    try:
        f = float(val)
    except (TypeError, ValueError):
        return False
    return not math.isnan(f) and not math.isinf(f) and 0.0 < f < IBKR_UNSET_DOUBLE_THRESHOLD


def _round_to_tick(price: float, min_tick: float = 0.01) -> float:
    """Redondea un precio límite al tick mínimo exacto del mercado para evitar IBKR Error 110."""
    tick = min_tick if (min_tick and min_tick > 0.0) else 0.01
    # En bolsas europeas de ETFs (Xetra, Gettex, Euronext), las tablas MiFID II (RTS 28)
    # establecen ticks de 0.01 € para precios >= 5.0 € y de 0.001 € para >= 1.0 €.
    # IBKR contractDetails devuelve minTick=0.0001 genérico que genera Error 110
    # si se envían más de 2 decimales en activos de precio ordinario.
    if price >= 5.0 and tick < 0.01:
        tick = 0.01
    elif price >= 1.0 and tick < 0.001:
        tick = 0.001

    steps = round(price / tick)
    decimals = 2 if tick >= 0.01 else (3 if tick >= 0.001 else 4)
    return round(steps * tick, decimals)


class IBKRBrokerAdapter(BaseBrokerAdapter):
    """
    Adaptador de ejecución para Interactive Brokers (IBKR Paper :4002 y IBKR Live :4001).
    Opera ETFs/ETCs europeos UCITS en EUR sobre cuentas Cash o Margin en IBKR Ireland (IBIE).
    """

    _io_lock = threading.RLock()
    _yahoo_eur_cache: dict[str, tuple[float, float]] = {}
    _min_tick_cache: dict[str, float] = {}
    _last_disconnect_by_key: dict[tuple[str, int, int], float] = {}

    CLIENT_RECONNECT_COOLDOWN_SEC: float = 0.35
    MAX_ORACLE_DIVERGENCE_PCT: float = 3.0
    EVENING_ORACLE_DIVERGENCE_PCT: float = 8.0
    MIN_ORDER_NOTIONAL_EUR: float = 25.0
    CASH_COMMISSION_RESERVE_MIN_EUR: float = 2.50
    CASH_COMMISSION_RESERVE_PCT: float = 0.002
    EVENING_OPEN_VENUES: tuple[str, ...] = ("TGATE", "FWB2", "SWB2", "GETTEX2", "GETTEX")

    def __init__(
        self,
        store: BotConfigStore,
        latest_prices: dict[str, float],
        mode: str = "PAPER",
        ib_factory: Callable[[], Any] | None = None,
        tcp_probe: Callable[[str, int, float], bool] | None = None,
        enable_yahoo_oracle: bool = True,
    ):
        super().__init__(store, latest_prices)
        self.mode = "LIVE_REAL" if str(mode).upper() == "LIVE_REAL" else "PAPER"
        self._ib_factory = ib_factory
        self._tcp_probe = tcp_probe or _tcp_port_open
        self._enable_yahoo_oracle = enable_yahoo_oracle

    @property
    def broker_label(self) -> str:
        return "IBKR Real" if self.mode == "LIVE_REAL" else "Paper Trading IBKR"

    def _endpoint_params(self, cfg: dict[str, Any]) -> tuple[str, int, int]:
        host = str(cfg.get("ibkr_host", "127.0.0.1")).strip() or "127.0.0.1"
        port_key = "ibkr_live_port" if self.mode == "LIVE_REAL" else "ibkr_paper_port"
        default_port = 4001 if self.mode == "LIVE_REAL" else 4002
        port = int(cfg.get(port_key, default_port) or default_port)
        base_cid = int(cfg.get("ibkr_client_id", 10) or 10)
        client_id = base_cid if self.mode == "PAPER" else base_cid + 100
        return host, port, client_id

    @staticmethod
    def _validate_account_safety(mode: str, accounts: list[str]) -> tuple[bool, str, str]:
        """Verifica que nunca se opere una cuenta Real en modo Paper ni viceversa."""
        cleaned = [str(a).strip().upper() for a in accounts if str(a).strip()]
        if not cleaned:
            return False, "", "IB Gateway conectado pero no devolvió cuentas gestionadas (managedAccounts vacío)."

        primary = cleaned[0]
        if mode == "PAPER":
            # En modo Paper TODAS las cuentas expuestas por la sesión deben ser Paper/Demo (DU... / DF...)
            non_paper = [a for a in cleaned if not (a.startswith("DU") or a.startswith("DF"))]
            if non_paper:
                return (
                    False,
                    primary,
                    (
                        f"BLOQUEO DE SEGURIDAD CRÍTICO: Modo IBKR_PAPER detectó cuenta REAL ({non_paper[0]}). "
                        "Verifica TRADING_MODE=paper y puerto 4002 antes de operar."
                    ),
                )
            return True, primary, ""

        # En modo LIVE_REAL exigimos cuenta real (no DU.../DF...)
        if primary.startswith("DU") or primary.startswith("DF"):
            return (
                False,
                primary,
                (
                    f"BLOQUEO DE ENTORNO: Modo IBKR_LIVE conectado a cuenta Paper ({primary}). "
                    "Usa el puerto 4001 para cuenta Real o selecciona IBKR_PAPER."
                ),
            )
        return True, primary, ""

    def _make_ib_instance(self) -> Any:
        if self._ib_factory is not None:
            return self._ib_factory()
        if ib_async is None:
            raise RuntimeError(
                "El paquete 'ib_async' no está instalado en el intérprete Python activo (.venv requerido)."
            )
        return ib_async.IB()

    def _build_stock_contract(self, spec: UcitsInstrumentSpec, exchange: str) -> Any:
        if ib_async is not None:
            return ib_async.Contract(
                secType="STK",
                symbol=spec.broker_symbol,
                secIdType="ISIN",
                secId=spec.isin,
                exchange=exchange,
                currency="EUR",
            )
        # Objeto ligero compatible para tests unitarios sin ib_async si fuera necesario
        return type(
            "SimpleContract",
            (),
            {
                "secType": "STK",
                "symbol": spec.broker_symbol,
                "localSymbol": spec.broker_symbol,
                "secIdType": "ISIN",
                "secId": spec.isin,
                "exchange": exchange,
                "currency": "EUR",
                "conId": 0,
            },
        )()

    def _build_limit_order(
        self, action: str, quantity: int, limit_price: float, client_oid: str, outside_rth: bool = True
    ) -> Any:
        if ib_async is not None:
            return ib_async.LimitOrder(
                action=action,
                totalQuantity=quantity,
                lmtPrice=limit_price,
                tif="DAY",
                orderRef=client_oid,
                outsideRth=outside_rth,
            )
        return type(
            "SimpleLimitOrder",
            (),
            {
                "action": action,
                "totalQuantity": quantity,
                "lmtPrice": limit_price,
                "tif": "DAY",
                "orderRef": client_oid,
                "outsideRth": outside_rth,
            },
        )()

    @contextmanager
    def _ib_session(self, cfg: dict[str, Any]) -> Iterator[tuple[Any, str]]:
        """Abre una sesión atómica y thread-safe contra IB Gateway local garantizando desconexión."""
        host, port, client_id = self._endpoint_params(cfg)
        if not self._tcp_probe(host, port, 0.8):
            raise ConnectionError(
                f"IB Gateway no responde en {host}:{port} ({self.broker_label}). "
                "Arranca el contenedor en deploy/ib-gateway o aprueba 2FA en IBKR Mobile."
            )

        with self._io_lock:
            _ensure_thread_event_loop()
            endpoint_key = (host, port, client_id)
            if self._ib_factory is None:
                last_disc = self._last_disconnect_by_key.get(endpoint_key, 0.0)
                elapsed = time.monotonic() - last_disc
                if 0.0 <= elapsed < self.CLIENT_RECONNECT_COOLDOWN_SEC:
                    time.sleep(self.CLIENT_RECONNECT_COOLDOWN_SEC - elapsed)

            ib = self._make_ib_instance()
            active_cid = client_id
            try:
                try:
                    ib.connect(host, port, clientId=active_cid, timeout=4.0, readonly=False)
                except (TimeoutError, asyncio.CancelledError, ConnectionError, OSError) as exc:
                    # IB Gateway releases disconnected clientIds asynchronously (Error 326 race).
                    # Retry once cleanly with an adjacent clientId after brief backoff.
                    try:
                        if getattr(ib, "isConnected", lambda: False)():
                            ib.disconnect()
                    except Exception:
                        pass
                    if self._ib_factory is None:
                        time.sleep(0.35)
                    ib = self._make_ib_instance()
                    active_cid = client_id + 1
                    try:
                        ib.connect(host, port, clientId=active_cid, timeout=4.0, readonly=False)
                    except (TimeoutError, asyncio.CancelledError) as retry_exc:
                        raise TimeoutError(
                            f"Desconectado de {self.broker_label} (Sin respuesta en puerto {port})"
                        ) from retry_exc
                    except Exception:
                        raise exc
                try:
                    # Tipo 3 = Delayed Free Fallback si aún no hay suscripción L1 de pago activa
                    ib.reqMarketDataType(3)
                except Exception:
                    pass
                accounts = list(ib.managedAccounts() or [])
                ok_safety, acct_id, safety_err = self._validate_account_safety(self.mode, accounts)
                if not ok_safety:
                    raise PermissionError(safety_err)
                yield ib, acct_id
            finally:
                try:
                    if getattr(ib, "isConnected", lambda: False)():
                        ib.disconnect()
                except Exception:
                    pass
                self._last_disconnect_by_key[(host, port, active_cid)] = time.monotonic()

    @staticmethod
    def _is_european_evening_session() -> bool:
        """True entre 17:30 y 22:55 Europe/Madrid (Xetra/Milán cerrados; Tradegate/Gettex/FWB2 abiertos)."""
        try:
            now_m = datetime.now(ZoneInfo("Europe/Madrid"))
            mins = now_m.hour * 60 + now_m.minute
            return (17 * 60 + 30) <= mins < (22 * 60 + 55)
        except Exception:
            return False

    @staticmethod
    def _contract_closes_before_evening(ib: Any, contract: Any) -> bool:
        """Detecta si el contrato calificado (p.ej. SMART anclado a BVME.ETF en ZS) cierra antes de las 21:55 CET."""
        prim = str(getattr(contract, "primaryExchange", "") or "").upper()
        exch = str(getattr(contract, "exchange", "") or "").upper()
        if exch == "SMART" and prim == "BVME.ETF":
            return True
        try:
            if hasattr(ib, "reqContractDetails"):
                details = ib.reqContractDetails(contract)
                if details:
                    hours_str = str(getattr(details[0], "tradingHours", "") or "")
                    # Formato IBKR: "20261201:0904-20261201:1840;..."
                    for seg in hours_str.split(";"):
                        if "-" in seg:
                            close_part = seg.split("-", 1)[1]
                            if ":" in close_part:
                                hhmm = close_part.split(":", 1)[1][:4]
                                if hhmm.isdigit():
                                    return int(hhmm) < 2200
        except Exception:
            pass
        return False

    def _qualify_ucits_contract(
        self, ib: Any, spec: UcitsInstrumentSpec, cfg: dict[str, Any]
    ) -> tuple[Any | None, float]:
        """Califica un contrato UCITS en EUR por ISIN probando el venue preferido y fallbacks abiertos en horario vespertino."""
        preferred = str(cfg.get("ibkr_exchange", "SMART") or "SMART").strip().upper()
        venues: list[str] = []
        for v in (preferred, "SMART", "TGATE", "FWB2", "SWB2", "GETTEX2", "GETTEX", "IBIS2", "IBIS"):
            if v and v not in venues:
                venues.append(v)

        is_evening = self._is_european_evening_session()
        fallback_contract: tuple[Any, float] | None = None

        for venue in venues:
            candidate = self._build_stock_contract(spec, venue)
            try:
                qualified_list = ib.qualifyContracts(candidate)
            except Exception:
                qualified_list = []
            if qualified_list:
                q_contract = qualified_list[0]
                if int(getattr(q_contract, "conId", 0) or 0) > 0:
                    min_tick = self._resolve_min_tick(ib, q_contract, spec.isin)
                    # En horario vespertino (17:30-22:55 CET), si SMART cierra antes de las 22:00
                    # (ej. ZS/SOYB anclado a BVME.ETF que cierra a las 18:40), preferir TGATE/FWB2/GETTEX2.
                    if is_evening and venue == "SMART" and self._contract_closes_before_evening(ib, q_contract):
                        fallback_contract = (q_contract, min_tick)
                        continue
                    return q_contract, min_tick
        if fallback_contract is not None:
            return fallback_contract
        return None, 0.01

    def _resolve_min_tick(self, ib: Any, contract: Any, isin: str) -> float:
        cached = self._min_tick_cache.get(isin)
        if cached is not None:
            return cached
        min_tick = 0.01
        try:
            if hasattr(ib, "reqContractDetails"):
                details = ib.reqContractDetails(contract)
                if details and getattr(details[0], "minTick", 0.0):
                    raw_tick = float(details[0].minTick)
                    if 0.0 < raw_tick < 1.0:
                        min_tick = raw_tick
        except Exception:
            pass
        self._min_tick_cache[isin] = min_tick
        return min_tick

    def _fetch_yahoo_price_eur(self, spec: UcitsInstrumentSpec) -> float:
        """Obtiene el último precio en EUR de Yahoo Finance (con caché de 20s) como oráculo secundario."""
        if not self._enable_yahoo_oracle:
            return 0.0
        now_ts = time.time()
        cached = self._yahoo_eur_cache.get(spec.yahoo_eur_ticker)
        if cached and (now_ts - cached[1]) < 20.0:
            return cached[0]
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{spec.yahoo_eur_ticker}?interval=1d&range=1d"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                meta = json.loads(resp.read().decode("utf-8"))["chart"]["result"][0]["meta"]
                ccy = str(meta.get("currency", "EUR")).upper()
                px = meta.get("regularMarketPrice")
                if ccy == "EUR" and _is_valid_price(px):
                    val = round(float(px), 4)
                    self._yahoo_eur_cache[spec.yahoo_eur_ticker] = (val, now_ts)
                    return val
        except Exception:
            pass
        return 0.0

    @staticmethod
    def _extract_ibkr_ticker_price(ticker: Any, side: str = "") -> float:
        """Extrae el mejor precio EUR de un Ticker de ib_async (ask en BUY / bid en SELL -> mid -> market -> last -> close)."""
        if ticker is None:
            return 0.0
        bid = getattr(ticker, "bid", None)
        ask = getattr(ticker, "ask", None)
        if _is_valid_price(bid) and _is_valid_price(ask):
            b_f, a_f = float(bid), float(ask)
            if a_f >= b_f and ((a_f - b_f) / b_f) <= 0.03:
                side_up = side.upper()
                if side_up == "BUY":
                    return round(a_f, 4)
                if side_up == "SELL":
                    return round(b_f, 4)
                return round((b_f + a_f) / 2.0, 4)

        if hasattr(ticker, "marketPrice"):
            try:
                mp = ticker.marketPrice()
                if _is_valid_price(mp):
                    return round(float(mp), 4)
            except Exception:
                pass

        for attr in ("last", "close"):
            val = getattr(ticker, attr, None)
            if _is_valid_price(val):
                return round(float(val), 4)
        return 0.0

    def resolve_execution_price_eur(
        self, ib: Any, contract: Any, spec: UcitsInstrumentSpec, side: str = ""
    ) -> tuple[float, str]:
        """Resuelve y valida cruzadamente el precio de referencia en EUR antes de emitir una LimitOrder."""
        ib_px = 0.0
        try:
            if hasattr(ib, "reqTickers"):
                tickers = ib.reqTickers(contract)
                if tickers:
                    ib_px = self._extract_ibkr_ticker_price(tickers[0], side=side)
        except Exception:
            ib_px = 0.0

        yahoo_px = self._fetch_yahoo_price_eur(spec)

        if ib_px > 0.0 and yahoo_px > 0.0:
            div_pct = abs(ib_px - yahoo_px) / yahoo_px * 100.0
            # Tras el cierre de Xetra/Euronext (17:30 CET), Yahoo deja de actualizar muchos ETFs EUR;
            # ampliamos el umbral de seguridad a 8% para no bloquear entradas válidas en tardes volátiles de Wall Street.
            max_div = (
                self.EVENING_ORACLE_DIVERGENCE_PCT
                if self._is_european_evening_session()
                else self.MAX_ORACLE_DIVERGENCE_PCT
            )
            if div_pct > max_div:
                return (
                    0.0,
                    (
                        f"GUARDIA DE ORÁCULO ACTIVADA en {spec.broker_symbol}: "
                        f"IBKR ({ib_px:.2f} €) difiere un {div_pct:.2f}% de Yahoo ({yahoo_px:.2f} €) "
                        f"(máx {max_div:.1f}%). Orden bloqueada por seguridad."
                    ),
                )
            return ib_px, "IBKR+Yahoo validado"

        if ib_px > 0.0:
            return ib_px, "IBKR directo"
        if yahoo_px > 0.0:
            return yahoo_px, "Oráculo Yahoo EUR (sin L1 tiempo real en IBKR)"
        return 0.0, f"Sin cotización EUR disponible en IBKR ni Yahoo para {spec.broker_symbol} ({spec.isin})."

    @staticmethod
    def compute_limit_price_eur(
        ref_price_eur: float,
        side: str,
        collar_bps: float = 8.0,
        min_tick: float = 0.01,
    ) -> float:
        """Calcula el precio límite agresivo-protegido aplicando el collar en puntos básicos."""
        bps = max(1.0, min(50.0, float(collar_bps)))
        factor = (1.0 + bps / 10000.0) if side.upper() == "BUY" else (1.0 - bps / 10000.0)
        return max(min_tick, _round_to_tick(ref_price_eur * factor, min_tick=min_tick))

    def _compute_ucits_stop_price_eur(
        self,
        internal_symbol: str,
        direction: str,
        raw_internal_stop_usd: float,
        ucits_ref_price_eur: float,
    ) -> float:
        """Convierte el stop ATR interno (en escala USD del subyacente) a escala EUR del ETF UCITS."""
        if raw_internal_stop_usd <= 0.0 or ucits_ref_price_eur <= 0.0:
            return 0.0
        int_ref = float(self.latest_prices.get(internal_symbol, 0.0))
        if int_ref <= 0.0:
            return 0.0

        if direction.upper() == "SHORT":
            # En DXS3 (-1x comprado LONG), una subida adversa de +X% en SPY/QQQ equivale a -X% en DXS3
            adverse_pct = max(0.005, (raw_internal_stop_usd - int_ref) / int_ref)
            return round(ucits_ref_price_eur * max(0.05, 1.0 - adverse_pct), 2)

        stop_ratio = raw_internal_stop_usd / int_ref
        if stop_ratio <= 0.0 or stop_ratio >= 1.5:
            return 0.0
        return round(ucits_ref_price_eur * stop_ratio, 2)

    @staticmethod
    def _extract_cash_and_margin_state(
        account_values: list[Any], acct_id: str
    ) -> tuple[float, float, float, bool, str]:
        """Extrae (NetLiquidation, TotalCashValue, SettledCash, is_margin, currency) priorizando EUR."""
        by_tag_ccy: dict[tuple[str, str], float] = {}
        for av in account_values or []:
            av_acct = str(getattr(av, "account", "") or "").upper()
            if acct_id and av_acct and av_acct not in (acct_id.upper(), "ALL"):
                continue
            tag = str(getattr(av, "tag", "") or "")
            ccy = str(getattr(av, "currency", "") or "").upper()
            if tag in ("NetLiquidation", "TotalCashValue", "SettledCash", "BuyingPower") and ccy:
                try:
                    by_tag_ccy[(tag, ccy)] = float(av.value)
                except (TypeError, ValueError):
                    continue

        for preferred_ccy in ("EUR", "BASE", "USD"):
            if ("NetLiquidation", preferred_ccy) in by_tag_ccy:
                net_liq = by_tag_ccy[("NetLiquidation", preferred_ccy)]
                has_total = ("TotalCashValue", preferred_ccy) in by_tag_ccy
                has_settled = ("SettledCash", preferred_ccy) in by_tag_ccy
                total_cash = by_tag_ccy.get(
                    ("TotalCashValue", preferred_ccy),
                    by_tag_ccy.get(("SettledCash", preferred_ccy), 0.0),
                )
                settled_cash = by_tag_ccy.get(("SettledCash", preferred_ccy), total_cash)
                buying_power = by_tag_ccy.get(("BuyingPower", preferred_ccy), 0.0)
                # En IBKR, las cuentas Margin exponen BuyingPower > 1.25x NetLiquidation y suelen omitir SettledCash
                is_margin = (buying_power > max(1.0, net_liq) * 1.25) or (has_total and not has_settled)
                resolved_ccy = "EUR" if preferred_ccy in ("EUR", "BASE") else preferred_ccy
                return net_liq, total_cash, settled_cash, is_margin, resolved_ccy

        return 0.0, 0.0, 0.0, False, "EUR"

    @classmethod
    def _extract_account_balances(cls, account_values: list[Any], acct_id: str) -> tuple[float, float, str]:
        """Extrae (NetLiquidation, TotalCashValue, currency) priorizando EUR y luego BASE."""
        net_liq, total_cash, _settled, _is_margin, resolved_ccy = cls._extract_cash_and_margin_state(
            account_values, acct_id
        )
        return net_liq, total_cash, resolved_ccy

    @staticmethod
    def _resolve_custody_symbols(contract: Any) -> tuple[str, str, str, str, bool]:
        """
        Resuelve (display_sym, isin, internal_symbol, slot_key, is_aegis_asset) desde un contrato IBKR,
        comprobando symbol, localSymbol e ISIN (p. ej. EGLN/PPFB, CRUDP/OD7F, SOYB/OD7Q, SXRC).
        """
        raw_sym = str(getattr(contract, "symbol", "") or "").strip().upper()
        local_sym = str(getattr(contract, "localSymbol", "") or raw_sym).strip().upper()
        sec_id = str(getattr(contract, "secId", "") or "").strip().upper()

        int_sym = (
            REVERSE_CUSTODY_TO_INTERNAL.get(sec_id)
            or REVERSE_CUSTODY_TO_INTERNAL.get(local_sym)
            or REVERSE_CUSTODY_TO_INTERNAL.get(raw_sym)
        )
        is_aegis = bool(
            int_sym
            or any(
                s.broker_symbol in (raw_sym, local_sym) or (sec_id and s.isin == sec_id)
                for s in IBKR_UCITS_EXECUTION_MAP.values()
            )
        )
        resolved_int = int_sym or raw_sym or local_sym
        is_dxs3 = (
            raw_sym in ("DXS3", "DBPG")
            or local_sym in ("DXS3", "DBPG")
            or sec_id == "LU0322251520"
            or resolved_int == "DXS3"
        )
        slot_key = "DXS3" if is_dxs3 else resolved_int
        display_sym = local_sym or raw_sym
        return display_sym, sec_id, resolved_int, slot_key, is_aegis

    @staticmethod
    def _find_ucits_spec_for_custody(
        held_sym: str, held_isin: str, held_slot: str, fallback_px: float
    ) -> UcitsInstrumentSpec:
        """Devuelve la especificación UCITS oficial correspondiente a una posición en custodia IBKR."""
        return next(
            (
                s
                for s in IBKR_UCITS_EXECUTION_MAP.values()
                if (held_isin and s.isin == held_isin)
                or s.broker_symbol == held_sym
                or (held_slot == "DXS3" and s.broker_symbol == "DXS3")
                or (held_slot != "DXS3" and s.internal_symbol == held_slot and s.broker_symbol != "DXS3")
            ),
            UcitsInstrumentSpec(
                internal_symbol=REVERSE_CUSTODY_TO_INTERNAL.get(held_sym, held_slot),
                broker_symbol=held_sym,
                isin=held_isin,
                yahoo_eur_ticker="",
                issuer=held_sym,
                fallback_eur_price=max(1.0, fallback_px),
            ),
        )

    def test_connection(self) -> tuple[bool, str]:
        cfg = self.store.get_config()
        try:
            with self._ib_session(cfg) as (_ib, acct_id):
                return True, f"Conectado a {self.broker_label} ({acct_id})"
        except Exception as exc:
            err_msg = str(exc).strip()
            if not err_msg or isinstance(exc, TimeoutError):
                _, port, _ = self._endpoint_params(cfg)
                err_msg = f"Desconectado de {self.broker_label} (Sin respuesta en puerto {port})"
            return False, err_msg

    def verify_ucits_contracts(self) -> dict[str, Any]:
        """Califica los 8 contratos UCITS/ETC europeos en IBKR y devuelve diagnóstico detallado."""
        cfg = self.store.get_config()
        verified: list[dict[str, Any]] = []
        missing: list[str] = []
        try:
            with self._ib_session(cfg) as (ib, acct_id):
                for key, spec in IBKR_UCITS_EXECUTION_MAP.items():
                    q_con, min_tick = self._qualify_ucits_contract(ib, spec, cfg)
                    if q_con is not None:
                        verified.append(
                            {
                                "slot": key,
                                "broker_symbol": getattr(q_con, "localSymbol", None) or spec.broker_symbol,
                                "isin": spec.isin,
                                "conId": int(getattr(q_con, "conId", 0)),
                                "exchange": getattr(q_con, "exchange", ""),
                                "primaryExchange": getattr(q_con, "primaryExchange", ""),
                                "currency": getattr(q_con, "currency", "EUR"),
                                "minTick": min_tick,
                            }
                        )
                    else:
                        missing.append(f"{spec.broker_symbol} ({spec.isin})")
        except Exception as exc:
            detail = str(exc).strip() or type(exc).__name__
            return {"ok": False, "message": f"No se pudo verificar el catálogo UCITS: {detail}", "contracts": []}

        ok = len(missing) == 0
        msg = (
            f"Catálogo UCITS verificado en cuenta {acct_id}: {len(verified)}/{len(IBKR_UCITS_EXECUTION_MAP)} "
            "instrumentos calificados por ISIN en EUR."
            if ok
            else f"Verificación parcial ({len(verified)}/{len(IBKR_UCITS_EXECUTION_MAP)}). Sin permisos/datos para: {', '.join(missing)}."
        )
        self.store.append_log(msg, "SUCCESS" if ok else "WARN")
        return {"ok": ok, "message": msg, "account": acct_id, "contracts": verified, "missing": missing}

    def get_portfolio_snapshot(self) -> dict[str, Any]:
        cfg = self.store.get_config()
        state = self.store.get_state()
        open_trades: list[Any] = []
        try:
            with self._ib_session(cfg) as (ib, acct_id):
                net_liq, cash, ccy = self._extract_account_balances(ib.accountValues(), acct_id)
                portfolio_items = list(ib.portfolio() or [])
                try:
                    open_trades = list(ib.openTrades() or [])
                except Exception:
                    open_trades = []
        except Exception:
            # Si IB Gateway está apagado, conservar el último estado local sin sobrescribir ni lanzar excepción
            return state

        prev_by_broker = {str(p.get("broker_symbol", "")).upper(): p for p in state.get("positions", [])}
        positions: list[dict[str, Any]] = []
        pos_val = 0.0
        unrealized = 0.0

        for item in portfolio_items:
            qty = float(getattr(item, "position", 0.0) or 0.0)
            if abs(qty) <= 1e-6:
                continue
            contract = getattr(item, "contract", None)
            raw_sym, sec_id, int_sym, _slot_key, _is_aegis = self._resolve_custody_symbols(contract)
            prev_p = prev_by_broker.get(raw_sym, {})
            if int_sym == "DXS3":
                int_sym = str(prev_p.get("internal_symbol") or "SPY")

            mkt_px = float(getattr(item, "marketPrice", 0.0) or 0.0)
            avg_cost = float(getattr(item, "averageCost", 0.0) or mkt_px)
            mkt_val = float(getattr(item, "marketValue", qty * mkt_px) or (qty * mkt_px))
            upnl = float(getattr(item, "unrealizedPNL", (mkt_px - avg_cost) * qty) or 0.0)

            pos_val += abs(mkt_val)
            unrealized += upnl
            cost_basis = max(1.0, abs(avg_cost * qty))
            positions.append(
                {
                    "internal_symbol": int_sym,
                    "broker_symbol": raw_sym,
                    "isin": sec_id or str(prev_p.get("isin", "")),
                    "currency": ccy,
                    "direction": "LONG" if qty >= 0 else "SHORT",
                    "motor": prev_p.get("motor", self.broker_label),
                    "tactical_motor": prev_p.get("tactical_motor", ""),
                    "stop_price": float(prev_p.get("stop_price", 0.0)),
                    "internal_stop_price": float(prev_p.get("internal_stop_price", 0.0)),
                    "tactical_weight_pct": float(prev_p.get("tactical_weight_pct", 0.0)),
                    "core_weight_pct": float(prev_p.get("core_weight_pct", 0.0)),
                    "reason": prev_p.get("reason", f"Custodia sincronizada desde {self.broker_label} ({acct_id})"),
                    "qty": round(abs(qty), 4),
                    "avg_entry_price": round(avg_cost, 4),
                    "current_price": round(mkt_px, 4),
                    "market_value_usd": round(abs(mkt_val), 2),
                    "weight_pct": round((abs(mkt_val) / max(1.0, net_liq)) * 100.0, 1) if net_liq > 0 else 0.0,
                    "unrealized_pnl_usd": round(upnl, 2),
                    "unrealized_pnl_pct": round((upnl / cost_basis) * 100.0, 2),
                    "opened_at": prev_p.get("opened_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                }
            )

        acct = state.setdefault("account", {})
        total_eq = round(net_liq if net_liq > 0 else (cash + pos_val), 2)
        effective_cash = total_eq if pos_val <= 0.001 else cash
        prev_init = float(acct.get("initial_capital", 0.0) or 0.0)
        # Si venimos del valor por defecto local (10000) o 0 y cambia a la cuenta IBKR, anclar capital base real
        if prev_init <= 0.0 or acct.get("ibkr_account_id") != acct_id:
            init_cap = total_eq if total_eq > 0 else float(cfg.get("allocated_capital_usd", 10000.0))
            peak_eq = total_eq
            acct["realized_pnl_usd"] = 0.0
        else:
            init_cap = prev_init
            peak_eq = max(float(acct.get("peak_equity_usd", total_eq)), total_eq)

        curr_dd = round(((total_eq - peak_eq) / max(1.0, peak_eq)) * 100.0, 2) if peak_eq > 0 else 0.0
        tot_ret = round(((total_eq - init_cap) / max(1.0, init_cap)) * 100.0, 2) if init_cap > 0 else 0.0

        acct.update(
            {
                "ibkr_account_id": acct_id,
                "currency": ccy,
                "initial_capital": round(init_cap, 2),
                "cash_usd": round(effective_cash, 2),
                "positions_value_usd": round(pos_val, 2),
                "total_equity_usd": total_eq,
                "total_equity_eur": (
                    total_eq
                    if ccy == "EUR"
                    else round(
                        total_eq
                        / max(
                            0.5,
                            ECBExchangeRateProvider(self.store.data_dir, allow_network=False).get_eur_usd_rate(
                                datetime.now().strftime("%Y-%m-%d")
                            ),
                        ),
                        2,
                    )
                ),
                "peak_equity_usd": round(peak_eq, 2),
                "current_dd_pct": curr_dd,
                "unrealized_pnl_usd": round(unrealized, 2),
                "total_return_pct": tot_ret,
            }
        )
        # Reconciliar órdenes pendientes (SUBMITTED / PRESUBMITTED) que ya expiraron en IBKR
        live_open_refs = {
            str(getattr(getattr(t, "order", None), "orderRef", "") or "").strip()
            for t in open_trades
            if str(getattr(getattr(t, "orderStatus", None), "status", "") or "").upper()
            in ("SUBMITTED", "PRESUBMITTED", "PENDINGSUBMIT")
        }
        held_broker_syms = {str(p.get("broker_symbol", "")).upper() for p in positions}
        today_str = datetime.now().strftime("%Y-%m-%d")
        for ord_h in state.get("orders_history", []):
            st_upper = str(ord_h.get("status", "")).upper()
            if st_upper not in ("SUBMITTED", "PRESUBMITTED", "PENDINGSUBMIT"):
                continue
            oid_ref = str(ord_h.get("client_order_id", "") or "").strip()
            if oid_ref and oid_ref in live_open_refs:
                continue
            ord_day = str(ord_h.get("time", ""))[:10]
            ord_sym = str(ord_h.get("symbol", "")).upper()
            if ord_day < today_str or ord_sym not in held_broker_syms:
                ord_h["status"] = "EXPIRED"
                exp_note = "Orden DAY no ejecutada / expirada en mercado"
                if exp_note not in str(ord_h.get("reason", "")):
                    ord_h["reason"] = f"{ord_h.get('reason', '')} [{exp_note}]".strip()

        state["positions"] = positions
        self.store.save_state(state)
        return state

    def _compute_deployable_capital(self, total_equity: float, cfg: dict[str, Any]) -> float:
        """Determina el capital desplegable aplicando techo en Real o ante cuentas Paper de 1M €."""
        alloc_cap = float(cfg.get("allocated_capital_usd", 0.0) or 0.0)
        if total_equity <= 0.0:
            return max(0.0, alloc_cap)
        if self.mode == "LIVE_REAL" and alloc_cap > 0.0:
            return min(total_equity, alloc_cap)
        # En IBKR Paper el saldo inicial por defecto suele ser 1.000.000 EUR; si supera >5x el capital configurado,
        # respetamos allocated_capital_usd para simular dimensionamiento realista con participaciones enteras.
        if self.mode == "PAPER" and alloc_cap > 0.0 and total_equity > (alloc_cap * 5.0):
            return min(total_equity, alloc_cap)
        return total_equity

    @staticmethod
    def _extract_commission_eur(trade: Any) -> float:
        """Suma las comisiones reales devueltas por IBKR filtrando el centinela DBL_MAX."""
        total_comm = 0.0
        for fill in getattr(trade, "fills", []) or []:
            rep = getattr(fill, "commissionReport", None)
            comm = getattr(rep, "commission", 0.0) if rep is not None else 0.0
            if _is_valid_price(comm):
                total_comm += float(comm)
        return round(total_comm, 4)

    @staticmethod
    def _wait_for_trade_ack(ib: Any, trade: Any, max_wait_sec: float = 3.5) -> str:
        """Espera brevemente confirmación/ejecución terminal de IB Gateway sin bloquear el servidor."""
        deadline = time.time() + max_wait_sec
        status = ""
        while time.time() < deadline:
            status = str(getattr(getattr(trade, "orderStatus", None), "status", "") or "")
            if status in ("Filled", "Cancelled", "ApiCancelled", "Inactive"):
                break
            try:
                ib.sleep(0.25)
            except Exception:
                break
            status = str(getattr(getattr(trade, "orderStatus", None), "status", "") or "")
            if status in ("Filled", "Cancelled", "ApiCancelled", "Inactive"):
                break
        return (status or "SUBMITTED").upper()

    def _append_eur_ledger_entries(self, executed_orders: list[dict[str, Any]], now_str: str) -> None:
        if not executed_orders:
            return
        env = "LIVE_REAL" if self.mode == "LIVE_REAL" else self.store.get_config().get("environment", "PAPER")
        for o in executed_orders:
            self.store.append_trade_ledger(
                {
                    "timestamp": now_str,
                    "environment": env,
                    "order_id": o.get("client_order_id") or f"ORD-IBKR-{int(time.time() * 1000)}",
                    "symbol": o.get("symbol"),
                    "ucits_ticker": o.get("symbol"),
                    "isin": o.get("isin"),
                    "side": o.get("side"),
                    "qty": o.get("qty"),
                    "price_usd": o.get("price"),
                    "notional_usd": o.get("notional_usd"),
                    "currency": "EUR",
                    "fx_eur_usd": 1.0,
                    "commission_usd": float(o.get("commission_eur", 0.0)),
                    "motor": o.get("motor"),
                    "reason": o.get("reason"),
                    "status": o.get("status", "FILLED"),
                }
            )

    def _apply_drawdown_guards(
        self,
        state: dict[str, Any],
        target_weights: dict[str, dict[str, Any]],
        cfg: dict[str, Any],
        bypass_dd_guard: bool,
    ) -> tuple[bool, dict[str, dict[str, Any]], str]:
        acct = state.get("account", {})
        current_dd = float(acct.get("current_dd_pct", 0.0))
        hard_kill = float(cfg.get("daily_kill_switch_dd_pct", -8.0))
        soft_guard = float(cfg.get("soft_guard_dd_pct", -6.0))

        if not bypass_dd_guard and current_dd <= hard_kill:
            acct["kill_switch_triggered"] = True
            self.store.save_state(state)
            msg = f"CORTAFUEGOS IBKR ACTIVADO: Drawdown ({current_dd:.2f}%) superó el límite de {hard_kill:.1f}%."
            self.store.append_log(msg, "WARN")
            return False, {}, msg

        if not bypass_dd_guard and current_dd <= soft_guard:
            old_map = {p["internal_symbol"]: p for p in state.get("positions", [])}
            filtered: dict[str, dict[str, Any]] = {}
            for int_sym, info in target_weights.items():
                motor = str(info.get("motor", ""))
                direction = str(info.get("direction", "LONG"))
                if int_sym in ("GLD", "TLT") or direction == "SHORT" or motor in ("M3_BEAR_SHORT", "CORE_DEFENSIVE"):
                    filtered[int_sym] = info
                elif int_sym in old_map:
                    old_w = float(old_map[int_sym].get("weight_pct", 0.0)) / 100.0
                    new_w = min(float(info.get("weight", 0.0)), old_w)
                    if new_w > 0.001:
                        mod = dict(info)
                        mod["weight"] = new_w
                        filtered[int_sym] = mod
            self.store.append_log(
                f"Cortafuegos Gradual IBKR Activo (DD={current_dd:.2f}%): Compras especulativas congeladas.",
                "WARN",
            )
            return True, filtered, ""

        return True, target_weights, ""

    @staticmethod
    def _translate_targets_to_ucits_plan(
        target_weights: dict[str, dict[str, Any]],
    ) -> dict[str, tuple[UcitsInstrumentSpec, dict[str, Any]]]:
        """Traduce pesos internos (incluyendo M3_BEAR_SHORT -> DXS3 LONG) al plan de activos UCITS."""
        plan: dict[str, tuple[UcitsInstrumentSpec, dict[str, Any]]] = {}
        for int_sym, raw_info in target_weights.items():
            w = float(raw_info.get("weight", 0.0))
            if w <= 0.001:
                continue
            if "BTC" in int_sym.upper():
                w = min(w, IdempotentOrderManager.MAX_BTC_ALLOCATION)

            direction = str(raw_info.get("direction", "LONG")).upper()
            spec_key = "SHORT_INVERSE" if direction == "SHORT" else int_sym.upper()
            spec = IBKR_UCITS_EXECUTION_MAP.get(spec_key)
            if spec is None:
                continue

            info_copy = dict(raw_info)
            info_copy["weight"] = w
            info_copy["internal_symbol"] = int_sym.upper()
            info_copy["original_direction"] = direction
            if spec.broker_symbol in plan:
                prev_spec, prev_info = plan[spec.broker_symbol]
                prev_info["weight"] = round(float(prev_info["weight"]) + w, 4)
                plan[spec.broker_symbol] = (prev_spec, prev_info)
            else:
                plan[spec.broker_symbol] = (spec, info_copy)
        return plan

    def execute_target_weights(
        self,
        target_weights: dict[str, dict[str, Any]],
        reason_summary: str,
        bypass_dd_guard_for_stop_exit: bool = False,
    ) -> tuple[bool, list[dict[str, Any]], str]:
        cfg = self.store.get_config()
        state = self.get_portfolio_snapshot()
        guard_ok, filtered_targets, guard_msg = self._apply_drawdown_guards(
            state, target_weights, cfg, bypass_dd_guard_for_stop_exit
        )
        if not guard_ok:
            return False, [], guard_msg

        ucits_plan = self._translate_targets_to_ucits_plan(filtered_targets)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # Collar dinámico vespertino: tras el cierre de Xetra (17:30 CET),
        # las horquillas de ETCs/inversos se ensanchan; ampliamos a 20 bps para cruzar el libro sin quedar colgados.
        base_collar = float(cfg.get("ibkr_limit_collar_bps", 8.0) or 8.0)
        collar_bps = max(base_collar, 20.0) if self._is_european_evening_session() else base_collar

        executed_orders: list[dict[str, Any]] = []
        pending_exchange_orders: list[dict[str, Any]] = []
        rejected_orders: list[dict[str, Any]] = []
        blocked_alerts: list[dict[str, Any]] = []
        target_meta_by_slot: dict[str, dict[str, Any]] = {}

        try:
            with self._ib_session(cfg) as (ib, acct_id):
                net_liq, total_cash, settled_cash, is_margin, _ = self._extract_cash_and_margin_state(
                    ib.accountValues(), acct_id
                )
                available_cash = total_cash if is_margin else min(total_cash, settled_cash)
                deployable_eur = self._compute_deployable_capital(net_liq, cfg)
                try:
                    if hasattr(ib, "reqAllOpenOrders"):
                        ib.reqAllOpenOrders()
                except Exception:
                    pass
                open_refs = {
                    str(getattr(getattr(t, "order", None), "orderRef", "") or "") for t in (ib.openTrades() or [])
                }

                # Inventario actual en custodia IBKR indexado por slot canónico (soporta symbol/localSymbol/ISIN)
                custody_map: dict[str, tuple[int, Any, float, str, str, bool]] = {}
                for p_item in ib.portfolio() or []:
                    qty_int = int(round(float(getattr(p_item, "position", 0.0) or 0.0)))
                    if qty_int <= 0:
                        continue
                    con = getattr(p_item, "contract", None)
                    disp_sym, held_isin, _int_sym, slot_key, is_aegis = self._resolve_custody_symbols(con)
                    avg_px = float(getattr(p_item, "averageCost", 0.0) or 0.0)
                    custody_map[slot_key] = (qty_int, con, avg_px, disp_sym, held_isin, is_aegis)

                ucits_by_slot: dict[str, tuple[UcitsInstrumentSpec, dict[str, Any]]] = {}
                for _b_sym, (spec, info) in ucits_plan.items():
                    slot_key = "DXS3" if info.get("original_direction") == "SHORT" else spec.internal_symbol
                    ucits_by_slot[slot_key] = (spec, info)

                sell_queue: list[dict[str, Any]] = []
                buy_queue: list[dict[str, Any]] = []

                # 1. Posiciones en custodia que deben cerrarse por completo (no están en ucits_by_slot)
                for held_slot, (
                    held_qty,
                    held_con,
                    held_avg_px,
                    held_sym,
                    held_isin,
                    is_aegis_asset,
                ) in custody_map.items():
                    if held_slot in ucits_by_slot:
                        continue
                    # Seguridad Patrimonial: El bot JAMÁS debe tocar ni liquidar activos personales
                    # del usuario ajenos al catálogo oficial de Aegis-Quant.
                    if not is_aegis_asset:
                        self.store.append_log(
                            f"Activo ajeno a Aegis-Quant ignorado en custodia: {held_sym} ({held_isin or 'Sin ISIN'}). "
                            "Preservado intacto sin liquidar.",
                            "INFO",
                        )
                        continue

                    spec_exit = self._find_ucits_spec_for_custody(held_sym, held_isin, held_slot, held_avg_px)
                    q_con, min_tick = (
                        self._qualify_ucits_contract(ib, spec_exit, cfg) if spec_exit.isin else (held_con, 0.01)
                    )
                    if q_con is None:
                        q_con = held_con
                    ref_px, px_note = self.resolve_execution_price_eur(ib, q_con, spec_exit, side="SELL")
                    if ref_px <= 0.0:
                        self.store.append_log(px_note, "ERROR")
                        blocked_alerts.append(
                            {
                                "time": now_str,
                                "broker": self.broker_label,
                                "symbol": spec_exit.broker_symbol,
                                "isin": spec_exit.isin,
                                "currency": "EUR",
                                "side": "SELL",
                                "qty": held_qty,
                                "price": round(held_avg_px, 4),
                                "notional_usd": round(held_qty * held_avg_px, 2),
                                "motor": "REBALANCE",
                                "reason": px_note,
                                "status": "BLOCKED",
                                "error_message": px_note,
                            }
                        )
                        continue
                    sell_queue.append(
                        {
                            "spec": spec_exit,
                            "contract": q_con,
                            "min_tick": min_tick,
                            "shares": held_qty,
                            "ref_px": ref_px,
                            "side": "SELL",
                            "motor": "REBALANCE",
                            "reason": f"Salida completa de posición ({reason_summary})",
                            "is_full_close": True,
                            "avg_entry_px": held_avg_px,
                        }
                    )

                # 2. Calcular deltas enteros para cada activo del plan objetivo
                for slot_key, (spec, info) in ucits_by_slot.items():
                    b_sym = spec.broker_symbol
                    q_con, min_tick = self._qualify_ucits_contract(ib, spec, cfg)
                    if q_con is None:
                        q_err = f"No se pudo calificar {spec.broker_symbol} ({spec.isin}) en IBKR."
                        self.store.append_log(q_err, "ERROR")
                        blocked_alerts.append(
                            {
                                "time": now_str,
                                "broker": self.broker_label,
                                "symbol": spec.broker_symbol,
                                "isin": spec.isin,
                                "currency": "EUR",
                                "side": "BUY",
                                "qty": 0,
                                "price": 0.0,
                                "notional_usd": 0.0,
                                "motor": str(info.get("motor", "CORE_BULL")),
                                "reason": q_err,
                                "status": "BLOCKED",
                                "error_message": q_err,
                            }
                        )
                        continue
                    # Dimensionar participaciones sobre precio medio (mid) y cruzar ask/bid al calcular el límite
                    ref_px, px_note = self.resolve_execution_price_eur(ib, q_con, spec)
                    if ref_px <= 0.0:
                        self.store.append_log(px_note, "ERROR")
                        blocked_alerts.append(
                            {
                                "time": now_str,
                                "broker": self.broker_label,
                                "symbol": spec.broker_symbol,
                                "isin": spec.isin,
                                "currency": "EUR",
                                "side": "BUY",
                                "qty": 0,
                                "price": 0.0,
                                "notional_usd": 0.0,
                                "motor": str(info.get("motor", "CORE_BULL")),
                                "reason": px_note,
                                "status": "BLOCKED",
                                "error_message": px_note,
                            }
                        )
                        continue

                    w = float(info["weight"])
                    target_notional = deployable_eur * w
                    target_shares = IdempotentOrderManager.calculate_discrete_shares(target_notional, ref_px, b_sym)
                    held_qty, _, held_avg_px, _, _, _ = custody_map.get(
                        slot_key, (0, None, ref_px, b_sym, spec.isin, True)
                    )
                    delta = target_shares - held_qty

                    raw_stop = float(info.get("stop_price", 0.0) or 0.0)
                    ucits_stop = self._compute_ucits_stop_price_eur(
                        info["internal_symbol"], info["original_direction"], raw_stop, ref_px
                    )
                    tac_motor = str(info.get("tactical_motor") or "")
                    if not tac_motor and str(info.get("motor", "")).startswith("M"):
                        tac_motor = str(info["motor"]).split("+")[0]
                    tac_w = float(info.get("tactical_weight", w if tac_motor else 0.0))
                    core_w = float(info.get("core_weight", max(0.0, w - tac_w)))

                    target_meta_by_slot[slot_key] = {
                        "internal_symbol": info["internal_symbol"],
                        "isin": spec.isin,
                        "motor": info.get("motor", "CORE_BULL"),
                        "tactical_motor": tac_motor,
                        "stop_price": ucits_stop,
                        "internal_stop_price": round(raw_stop, 2),
                        "tactical_weight_pct": round(tac_w * 100.0, 1),
                        "core_weight_pct": round(core_w * 100.0, 1),
                        "reason": info.get("reason", reason_summary),
                    }

                    if delta == 0 or (abs(delta) * ref_px < self.MIN_ORDER_NOTIONAL_EUR and target_shares > 0):
                        continue

                    item_payload = {
                        "spec": spec,
                        "contract": q_con,
                        "min_tick": min_tick,
                        "shares": abs(delta),
                        "ref_px": ref_px,
                        "side": "BUY" if delta > 0 else "SELL_PARTIAL",
                        "motor": str(info.get("motor", "CORE_BULL")),
                        "reason": str(info.get("reason", reason_summary)),
                        "is_full_close": target_shares == 0 and held_qty > 0,
                        "avg_entry_px": held_avg_px,
                    }
                    if delta < 0:
                        sell_queue.append(item_payload)
                    else:
                        buy_queue.append(item_payload)

                # 3. Ejecutar primero TODAS las ventas (libera liquidez en cuentas Cash) y luego compras
                for ord_req in sell_queue + buy_queue:
                    spec = ord_req["spec"]
                    is_buy = ord_req["side"] == "BUY"
                    ib_action = "BUY" if is_buy else "SELL"
                    exec_ref_px, _ = self.resolve_execution_price_eur(ib, ord_req["contract"], spec, side=ib_action)
                    lmt_base_px = exec_ref_px if exec_ref_px > 0.0 else ord_req["ref_px"]
                    lmt_px = self.compute_limit_price_eur(
                        lmt_base_px, ib_action, collar_bps=collar_bps, min_tick=ord_req["min_tick"]
                    )
                    shares_to_send = int(ord_req["shares"])

                    if is_buy:
                        fee_reserve = max(
                            self.CASH_COMMISSION_RESERVE_MIN_EUR,
                            shares_to_send * lmt_px * self.CASH_COMMISSION_RESERVE_PCT,
                        )
                        spendable = max(0.0, available_cash - fee_reserve)
                        affordable_shares = IdempotentOrderManager.calculate_discrete_shares(
                            spendable, lmt_px, spec.broker_symbol
                        )
                        shares_to_send = min(shares_to_send, affordable_shares)
                        if shares_to_send <= 0:
                            self.store.append_log(
                                f"Compra omitida en {spec.broker_symbol}: liquidez EUR insuficiente tras reserva de comisión.",
                                "WARN",
                            )
                            continue

                    client_oid = IdempotentOrderManager.generate_client_order_id(
                        now_str[:10], ord_req["motor"], spec.broker_symbol, ord_req["side"]
                    )
                    if client_oid in open_refs:
                        self.store.append_log(
                            f"Idempotencia activa: orden {client_oid} ya figura abierta en IBKR.", "INFO"
                        )
                        continue

                    ib_order = self._build_limit_order(ib_action, shares_to_send, lmt_px, client_oid)
                    trade = ib.placeOrder(ord_req["contract"], ib_order)
                    status_str = self._wait_for_trade_ack(ib, trade)

                    # Auto-recuperación de Warning 399 (mercado cerrado en SMART/BVME.ETF hasta mañana):
                    # cancelamos la orden encolada y reintentamos en un venue abierto en horario vespertino.
                    has_w399 = any(
                        getattr(l, "errorCode", 0) == 399
                        or "will not be placed at the exchange until" in str(getattr(l, "message", "")).lower()
                        for l in getattr(trade, "log", [])
                    )
                    if status_str != "FILLED" and has_w399:
                        cur_exch = str(getattr(ord_req["contract"], "exchange", "") or "").upper()
                        try:
                            ib.cancelOrder(trade.order)
                        except Exception:
                            pass
                        for alt_venue in self.EVENING_OPEN_VENUES:
                            if alt_venue == cur_exch:
                                continue
                            alt_cand = self._build_stock_contract(spec, alt_venue)
                            try:
                                alt_q = ib.qualifyContracts(alt_cand)
                            except Exception:
                                alt_q = []
                            if not alt_q or int(getattr(alt_q[0], "conId", 0) or 0) <= 0:
                                continue
                            self.store.append_log(
                                f"Auto-recuperación Warning 399 en {spec.broker_symbol} ({cur_exch} cerrado): "
                                f"reenrutando orden a {alt_venue}.",
                                "WARN",
                            )
                            retry_oid = f"{client_oid}-{alt_venue[:3]}"
                            retry_order = self._build_limit_order(ib_action, shares_to_send, lmt_px, retry_oid)
                            trade = ib.placeOrder(alt_q[0], retry_order)
                            status_str = self._wait_for_trade_ack(ib, trade)
                            client_oid = retry_oid
                            if status_str == "FILLED":
                                break
                            still_blocked = any(
                                getattr(l, "errorCode", 0) in (399, 10311) for l in getattr(trade, "log", [])
                            )
                            if still_blocked:
                                try:
                                    ib.cancelOrder(trade.order)
                                except Exception:
                                    pass
                                continue
                            break

                    # Auto-recuperación de Error 110 (Tick Size Inválido):
                    if status_str in ("CANCELLED", "APICANCELLED") and any(
                        getattr(l, "errorCode", 0) == 110
                        or "minimum price variation" in str(getattr(l, "message", "")).lower()
                        for l in getattr(trade, "log", [])
                    ):
                        safe_lmt_px = round(lmt_px, 2)
                        self.store.append_log(
                            f"Auto-recuperación por Error 110 en {spec.broker_symbol}: "
                            f"reintentando con tick 0.01 € ({safe_lmt_px:.2f} €).",
                            "WARN",
                        )
                        retry_oid = f"{client_oid}-R1"
                        retry_order = self._build_limit_order(ib_action, shares_to_send, safe_lmt_px, retry_oid)
                        trade = ib.placeOrder(ord_req["contract"], retry_order)
                        status_str = self._wait_for_trade_ack(ib, trade)
                        if status_str not in ("CANCELLED", "APICANCELLED", "INACTIVE"):
                            lmt_px = safe_lmt_px
                            client_oid = retry_oid

                    # Auto-recuperación de Error 201 (liquidez/margen ligeramente insuficiente en BUY):
                    if (
                        is_buy
                        and shares_to_send > 1
                        and status_str in ("CANCELLED", "APICANCELLED", "INACTIVE")
                        and any(
                            getattr(l, "errorCode", 0) == 201
                            or "insufficient" in str(getattr(l, "message", "")).lower()
                            or "cash needed" in str(getattr(l, "message", "")).lower()
                            for l in getattr(trade, "log", [])
                        )
                    ):
                        trimmed_shares = max(1, min(shares_to_send - 1, int(shares_to_send * 0.95)))
                        self.store.append_log(
                            f"Auto-recuperación Error 201 en {spec.broker_symbol}: "
                            f"ajustando cantidad de {shares_to_send} a {trimmed_shares} uds.",
                            "WARN",
                        )
                        retry_oid = f"{client_oid}-C1"
                        retry_order = self._build_limit_order(ib_action, trimmed_shares, lmt_px, retry_oid)
                        trade = ib.placeOrder(ord_req["contract"], retry_order)
                        status_str = self._wait_for_trade_ack(ib, trade)
                        if status_str not in ("CANCELLED", "APICANCELLED", "INACTIVE"):
                            shares_to_send = trimmed_shares
                            client_oid = retry_oid

                    if status_str in ("CANCELLED", "APICANCELLED", "INACTIVE"):
                        err_msgs = "; ".join(
                            str(getattr(l, "message", ""))
                            for l in getattr(trade, "log", [])
                            if getattr(l, "message", "")
                        )
                        fail_msg = (
                            f"⚠️ ORDEN RECHAZADA EN IBKR: {spec.broker_symbol} ({ord_req['side']} {shares_to_send} @ {lmt_px} €). "
                            f"Estado: {status_str}. Motivo: {err_msgs or 'Rechazo del mercado'}"
                        )
                        self.store.append_log(fail_msg, "ERROR")

                        rej_record: dict[str, Any] = {
                            "time": now_str,
                            "broker": self.broker_label,
                            "client_order_id": client_oid,
                            "symbol": spec.broker_symbol,
                            "isin": spec.isin,
                            "currency": "EUR",
                            "side": ord_req["side"],
                            "qty": shares_to_send,
                            "price": round(lmt_px, 4),
                            "limit_price": lmt_px,
                            "notional_usd": round(shares_to_send * lmt_px, 2),
                            "commission_eur": 0.0,
                            "motor": ord_req["motor"],
                            "reason": f"Rechazada por IBKR ({status_str}): {err_msgs or 'Orden descartada por bróker'}",
                            "status": "REJECTED",
                            "error_message": err_msgs or f"Estado: {status_str}",
                        }
                        rejected_orders.append(rej_record)
                        continue

                    if status_str != "FILLED":
                        notional_pending = round(shares_to_send * lmt_px, 2)
                        if is_buy:
                            available_cash = max(0.0, available_cash - notional_pending)
                        pending_exchange_orders.append(
                            {
                                "time": now_str,
                                "broker": self.broker_label,
                                "client_order_id": client_oid,
                                "symbol": spec.broker_symbol,
                                "isin": spec.isin,
                                "currency": "EUR",
                                "side": "SELL" if ord_req["is_full_close"] else ord_req["side"],
                                "qty": shares_to_send,
                                "price": round(lmt_px, 4),
                                "limit_price": lmt_px,
                                "notional_usd": notional_pending,
                                "commission_eur": 0.0,
                                "motor": ord_req["motor"],
                                "reason": ord_req["reason"],
                                "status": status_str,
                            }
                        )
                        self.store.append_log(
                            f"Orden {client_oid} enviada al libro IBKR ({status_str}) para {spec.broker_symbol}; "
                            "pendiente de ejecución antes de anotar en libro fiscal.",
                            "INFO",
                        )
                        continue

                    avg_fill = float(getattr(getattr(trade, "orderStatus", None), "avgFillPrice", 0.0) or 0.0)
                    exec_px = avg_fill if _is_valid_price(avg_fill) else lmt_px
                    comm_eur = self._extract_commission_eur(trade)
                    notional_eur = round(shares_to_send * exec_px, 2)

                    if is_buy:
                        available_cash = max(0.0, available_cash - notional_eur - comm_eur)
                    elif is_margin:
                        # En cuenta Cash (T+1/T+2), no reutilizar de inmediato efectivo no liquidado de ventas hoy
                        available_cash += max(0.0, notional_eur - comm_eur)

                    order_record: dict[str, Any] = {
                        "time": now_str,
                        "broker": self.broker_label,
                        "client_order_id": client_oid,
                        "symbol": spec.broker_symbol,
                        "isin": spec.isin,
                        "currency": "EUR",
                        "side": "SELL" if ord_req["is_full_close"] else ord_req["side"],
                        "qty": shares_to_send,
                        "price": round(exec_px, 4),
                        "limit_price": lmt_px,
                        "notional_usd": notional_eur,
                        "commission_eur": comm_eur,
                        "motor": ord_req["motor"],
                        "reason": ord_req["reason"],
                        "status": "FILLED",
                    }
                    if not is_buy and ord_req["avg_entry_px"] > 0:
                        entry_px = float(ord_req["avg_entry_px"])
                        pnl_eur = round((exec_px - entry_px) * shares_to_send - comm_eur, 2)
                        pnl_pct = round(((exec_px - entry_px) / entry_px) * 100.0, 2)
                        order_record.update(
                            {
                                "is_closed_trade": bool(ord_req["is_full_close"]),
                                "entry_price": round(entry_px, 4),
                                "exit_price": round(exec_px, 4),
                                "realized_pnl_usd": pnl_eur,
                                "realized_pnl_pct": pnl_pct,
                                "closed_at": now_str,
                                "direction": "LONG",
                            }
                        )
                    executed_orders.append(order_record)
        except Exception as exc:
            detail = str(exc).strip() or type(exc).__name__
            err = f"Error operativo durante rebalanceo IBKR: {detail}"
            self.store.append_log(err, "ERROR")
            return False, executed_orders, err

        # Refrescar custodia real tras el envío y enriquecer metadatos tácticos/stops.
        # IBKR puede tardar 1-3s en reflejar una compra recién ejecutada en ib.portfolio().
        filled_buy_orders = [o for o in executed_orders if str(o.get("side", "")).upper() == "BUY"]
        filled_buy_syms = {str(o.get("symbol", "")).upper() for o in filled_buy_orders}
        updated_state = self.get_portfolio_snapshot()
        if filled_buy_syms:
            for _ in range(2):
                present_syms = {str(p.get("broker_symbol", "")).upper() for p in updated_state.get("positions", [])}
                if filled_buy_syms.issubset(present_syms):
                    break
                time.sleep(1.5)
                updated_state = self.get_portfolio_snapshot()

            # Fallback defensivo: si IBKR aún no propagó un BUY ya confirmado como FILLED,
            # proyectarlo en memoria para no perder metadatos tácticos ni reportar 100% liquidez.
            present_syms = {str(p.get("broker_symbol", "")).upper() for p in updated_state.get("positions", [])}
            total_eq_ref = float(updated_state.get("account", {}).get("total_equity_usd", 0.0) or 0.0)
            added_val = 0.0
            for buy_ord in filled_buy_orders:
                b_sym = str(buy_ord.get("symbol", "")).upper()
                if b_sym in present_syms:
                    continue
                b_isin = str(buy_ord.get("isin", "")).upper()
                slot_k = (
                    "DXS3"
                    if (b_sym in ("DXS3", "DBPG") or b_isin == "LU0322251520")
                    else REVERSE_CUSTODY_TO_INTERNAL.get(b_sym, b_sym)
                )
                meta = target_meta_by_slot.get(slot_k, {})
                mkt_val = float(buy_ord.get("notional_usd", 0.0) or 0.0)
                qty_filled = float(buy_ord.get("qty", 0.0) or 0.0)
                px_filled = float(buy_ord.get("price", 0.0) or 0.0)
                synth_pos: dict[str, Any] = {
                    "internal_symbol": meta.get("internal_symbol", slot_k),
                    "broker_symbol": b_sym,
                    "isin": b_isin or meta.get("isin", ""),
                    "currency": "EUR",
                    "direction": "LONG",
                    "motor": meta.get("motor", buy_ord.get("motor", self.broker_label)),
                    "tactical_motor": meta.get("tactical_motor", ""),
                    "stop_price": float(meta.get("stop_price", 0.0)),
                    "internal_stop_price": float(meta.get("internal_stop_price", 0.0)),
                    "tactical_weight_pct": float(meta.get("tactical_weight_pct", 0.0)),
                    "core_weight_pct": float(meta.get("core_weight_pct", 0.0)),
                    "reason": meta.get("reason", buy_ord.get("reason", "")),
                    "qty": round(qty_filled, 4),
                    "avg_entry_price": round(px_filled, 4),
                    "current_price": round(px_filled, 4),
                    "market_value_usd": round(mkt_val, 2),
                    "weight_pct": round((mkt_val / max(1.0, total_eq_ref)) * 100.0, 1) if total_eq_ref > 0 else 0.0,
                    "unrealized_pnl_usd": 0.0,
                    "unrealized_pnl_pct": 0.0,
                    "opened_at": now_str,
                }
                updated_state.setdefault("positions", []).append(synth_pos)
                added_val += mkt_val
            if added_val > 0.0:
                acct = updated_state.setdefault("account", {})
                cur_pos_val = float(acct.get("positions_value_usd", 0.0) or 0.0)
                cur_cash = float(acct.get("cash_usd", 0.0) or 0.0)
                acct["positions_value_usd"] = round(cur_pos_val + added_val, 2)
                acct["cash_usd"] = round(max(0.0, cur_cash - added_val), 2)

        for pos in updated_state.get("positions", []):
            pos_bsym = str(pos.get("broker_symbol", "")).upper()
            pos_isin = str(pos.get("isin", "")).upper()
            pos_slot = (
                "DXS3"
                if (pos_bsym in ("DXS3", "DBPG") or pos_isin == "LU0322251520")
                else str(pos.get("internal_symbol", "")).upper()
            )
            meta = target_meta_by_slot.get(pos_slot)
            if meta:
                pos.update(meta)

        realized_delta = sum(float(o.get("realized_pnl_usd", 0.0)) for o in executed_orders if "realized_pnl_usd" in o)
        if realized_delta != 0.0:
            updated_state["account"]["realized_pnl_usd"] = round(
                float(updated_state["account"].get("realized_pnl_usd", 0.0)) + realized_delta, 2
            )

        updated_state["orders_history"] = (
            executed_orders + pending_exchange_orders + rejected_orders + updated_state.get("orders_history", [])
        )[:100]
        alert_records = rejected_orders + blocked_alerts
        if alert_records:
            updated_state["last_rejected_orders"] = alert_records
        else:
            updated_state.pop("last_rejected_orders", None)
        updated_state["last_scan_time"] = now_str
        self.store.save_state(updated_state)
        self._append_eur_ledger_entries(executed_orders, now_str)

        rej_suffix = f" ({len(rejected_orders)} rechazada(s))" if rejected_orders else ""
        pend_suffix = f" ({len(pending_exchange_orders)} pendiente(s) en libro)" if pending_exchange_orders else ""
        msg = (
            f"{self.broker_label}: {len(executed_orders)} órdenes ejecutadas{pend_suffix}{rej_suffix} | "
            f"{len(updated_state.get('positions', []))} posiciones UCITS en custodia."
        )
        self.store.append_log(msg, "SUCCESS" if not rejected_orders else "WARN")
        return len(rejected_orders) == 0, executed_orders, msg

    def close_all_positions(self, reason: str = "Botón de Pánico / Cierre Total desde Web") -> tuple[bool, str]:
        cfg = self.store.get_config()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        collar_bps = max(15.0, float(cfg.get("ibkr_limit_collar_bps", 8.0) or 8.0))
        liquidated: list[dict[str, Any]] = []

        try:
            with self._ib_session(cfg) as (ib, _acct_id):
                # 1. Cancelar órdenes abiertas primero
                for open_t in list(ib.openTrades() or []):
                    try:
                        ib.cancelOrder(open_t.order)
                    except Exception:
                        pass

                portfolio_items = [
                    p for p in (ib.portfolio() or []) if abs(float(getattr(p, "position", 0.0) or 0.0)) > 1e-6
                ]
                if not portfolio_items:
                    msg = f"{self.broker_label}: No había posiciones abiertas. La cuenta ya está 100% en liquidez."
                    self.store.append_log(msg, "INFO")
                    return True, msg

                for p_item in portfolio_items:
                    raw_qty = float(getattr(p_item, "position", 0.0) or 0.0)
                    shares = abs(int(round(raw_qty)))
                    if shares <= 0:
                        continue
                    con = getattr(p_item, "contract", None)
                    sym, isin, _int_sym, slot_key, is_aegis_asset = self._resolve_custody_symbols(con)

                    # Seguridad Patrimonial: El bot JAMÁS debe liquidar activos personales ajenos a Aegis-Quant
                    if not is_aegis_asset:
                        self.store.append_log(
                            f"Cierre de emergencia: Activo ajeno a Aegis-Quant ignorado en custodia: {sym} ({isin or 'Sin ISIN'}). "
                            "Preservado intacto.",
                            "INFO",
                        )
                        continue

                    avg_px = float(getattr(p_item, "averageCost", 0.0) or 0.0)
                    mkt_px = float(getattr(p_item, "marketPrice", 0.0) or avg_px)

                    spec = self._find_ucits_spec_for_custody(sym, isin, slot_key, mkt_px)
                    q_con, min_tick = self._qualify_ucits_contract(ib, spec, cfg) if spec.isin else (con, 0.01)
                    if q_con is None:
                        q_con = con
                    ref_px, _ = self.resolve_execution_price_eur(ib, q_con, spec)
                    if ref_px <= 0.0:
                        ref_px = max(0.05, mkt_px)

                    ib_action = "SELL" if raw_qty > 0 else "BUY"
                    lmt_px = self.compute_limit_price_eur(ref_px, ib_action, collar_bps=collar_bps, min_tick=min_tick)
                    client_oid = IdempotentOrderManager.generate_client_order_id(
                        now_str[:10], "KILL_SWITCH", sym, "LIQUIDATE_ALL"
                    )
                    ib_order = self._build_limit_order(ib_action, shares, lmt_px, client_oid)
                    trade = ib.placeOrder(q_con, ib_order)
                    status_str = self._wait_for_trade_ack(ib, trade, max_wait_sec=3.0)
                    avg_fill = float(getattr(getattr(trade, "orderStatus", None), "avgFillPrice", 0.0) or 0.0)
                    exec_px = avg_fill if _is_valid_price(avg_fill) else lmt_px
                    comm_eur = self._extract_commission_eur(trade)
                    pnl_eur = round((exec_px - avg_px) * shares - comm_eur, 2) if avg_px > 0 else 0.0
                    pnl_pct = round(((exec_px - avg_px) / avg_px) * 100.0, 2) if avg_px > 0 else 0.0

                    liquidated.append(
                        {
                            "time": now_str,
                            "broker": self.broker_label,
                            "client_order_id": client_oid,
                            "symbol": sym,
                            "isin": spec.isin or isin,
                            "currency": "EUR",
                            "side": "LIQUIDATE_ALL",
                            "qty": shares,
                            "price": round(exec_px, 4),
                            "limit_price": lmt_px,
                            "notional_usd": round(shares * exec_px, 2),
                            "commission_eur": comm_eur,
                            "motor": "KILL_SWITCH",
                            "reason": reason,
                            "status": "FILLED" if status_str == "FILLED" else status_str,
                            "is_closed_trade": True,
                            "entry_price": round(avg_px, 4),
                            "exit_price": round(exec_px, 4),
                            "realized_pnl_usd": pnl_eur,
                            "realized_pnl_pct": pnl_pct,
                            "closed_at": now_str,
                            "direction": "LONG" if raw_qty > 0 else "SHORT",
                        }
                    )
        except Exception as exc:
            err = f"Error durante liquidación de emergencia en IBKR: {exc}"
            self.store.append_log(err, "ERROR")
            return False, err

        updated_state = self.get_portfolio_snapshot()
        updated_state["orders_history"] = (liquidated + updated_state.get("orders_history", []))[:100]
        self.store.save_state(updated_state)
        self._append_eur_ledger_entries(liquidated, now_str)

        msg = f"{self.broker_label}: Cierre de emergencia enviado para {len(liquidated)} posiciones UCITS."
        self.store.append_log(msg, "WARN")
        return True, msg

    def verify_account_flat(self) -> tuple[bool, str, int, int]:
        """
        Verifica si la cuenta IBKR está completamente plana (0 posiciones Aegis y 0 órdenes pendientes)
        antes de permitir una conmutación de entorno de LIVE_REAL a PAPER.
        Retorna: (is_flat, mensaje, posiciones_count, ordenes_count)
        """
        cfg = self.store.get_config()
        try:
            with self._ib_session(cfg) as (ib, acct_id):
                open_trades = [
                    t
                    for t in (ib.openTrades() or [])
                    if getattr(getattr(t, "orderStatus", None), "status", "")
                    in ("Submitted", "PreSubmitted", "PendingSubmit")
                ]
                portfolio_items = [
                    p for p in (ib.portfolio() or []) if abs(float(getattr(p, "position", 0.0) or 0.0)) > 1e-6
                ]
                aegis_positions: list[str] = []
                for p in portfolio_items:
                    con = getattr(p, "contract", None)
                    sym, _isin, _int_sym, _slot_key, is_aegis = self._resolve_custody_symbols(con)
                    if is_aegis:
                        aegis_positions.append(sym)

                if aegis_positions or open_trades:
                    msg = (
                        f"La cuenta {self.broker_label} ({acct_id}) tiene {len(aegis_positions)} "
                        f"posiciones Aegis abiertas ({', '.join(aegis_positions)}) y {len(open_trades)} órdenes pendientes."
                    )
                    return False, msg, len(aegis_positions), len(open_trades)

                return True, f"Cuenta {self.broker_label} ({acct_id}) verificada plana (0 posiciones, 0 órdenes).", 0, 0
        except Exception as exc:
            return False, f"No se pudo verificar la custodia en {self.broker_label}: {exc}", -1, -1
