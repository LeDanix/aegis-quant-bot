"""
Suite de Tests Unitarios e Integración para Interactive Brokers (IBKR Paper :4002 y Real :4001)
(tests/test_ibkr_adapter.py).

Verifica sin necesidad de red ni contenedor activo:
  1. Respuesta rápida y segura cuando IB Gateway local (:4002) está apagado.
  2. Candado cruzado de seguridad Paper vs Real (bloqueo estricto de cuentas U... en modo PAPER).
  3. Calificación de los 8 contratos europeos UCITS/ETC por ISIN + EUR (TGATE y fallback SMART).
  4. Dimensionamiento en participaciones enteras (floor), orden de ejecución SELL antes que BUY,
     órdenes LimitOrder DAY con collar en bps, idempotencia por orderRef y traducción M3 -> DXS3.
  5. Guardia de Doble Oráculo EUR (bloqueo ante divergencia > 1.5% entre IBKR y Yahoo EUR).
  6. Conciliación de custodia con clave 'qty' y auditoría fiscal AEAT (EUR + ISIN + Modelo 720).
  7. Integración con LiveBotController y escalado de stops EUR en el Centinela Intradía.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

from aegis_quant.live.bot_controller import LiveBotController
from aegis_quant.live.config_store import BotConfigStore
from aegis_quant.live.ibkr_adapter import IBKR_UCITS_EXECUTION_MAP, IBKRBrokerAdapter
from aegis_quant.live.reconciliation_service import StateReconciliationService
from aegis_quant.tax.spanish_tax_engine import SpanishTaxAuditor


@dataclass
class _FakeAccountValue:
    account: str
    tag: str
    value: str
    currency: str


@dataclass
class _FakeContract:
    secType: str = "STK"
    symbol: str = ""
    localSymbol: str = ""
    secIdType: str = "ISIN"
    secId: str = ""
    exchange: str = "TGATE"
    primaryExchange: str = "IBIS"
    currency: str = "EUR"
    conId: int = 0


@dataclass
class _FakePortfolioItem:
    contract: _FakeContract
    position: float
    marketPrice: float
    marketValue: float
    averageCost: float
    unrealizedPNL: float = 0.0


@dataclass
class _FakeTicker:
    bid: float = 0.0
    ask: float = 0.0
    last: float = 0.0
    close: float = 0.0

    def marketPrice(self) -> float:
        if self.bid > 0 and self.ask > 0:
            return (self.bid + self.ask) / 2.0
        return self.last or self.close


@dataclass
class _FakeCommissionReport:
    commission: float = 1.25


@dataclass
class _FakeFill:
    commissionReport: _FakeCommissionReport = field(default_factory=_FakeCommissionReport)


@dataclass
class _FakeOrderStatus:
    status: str = "Filled"
    avgFillPrice: float = 0.0


@dataclass
class _FakeTradeLogEntry:
    message: str = ""
    errorCode: int = 0


@dataclass
class _FakeTrade:
    contract: Any
    order: Any
    orderStatus: _FakeOrderStatus
    fills: list[_FakeFill] = field(default_factory=list)
    log: list[Any] = field(default_factory=list)


class _FakeIBGatewayState:
    """Estado compartido simulado de IB Gateway para verificar persistencia entre sesiones."""

    def __init__(
        self,
        accounts: list[str] | None = None,
        cash_eur: float = 10000.0,
        currency: str = "EUR",
        smart_only_isins: set[str] | None = None,
    ):
        self.accounts = accounts if accounts is not None else ["DU7654321"]
        self.cash = cash_eur
        self.currency = currency
        self.smart_only_isins = smart_only_isins or set()
        self.reject_all_orders: bool = False
        self.positions: dict[str, _FakePortfolioItem] = {}
        self.open_trades: list[_FakeTrade] = []
        self.placed_orders_log: list[tuple[str, str, int, float, str]] = []
        self.prices_eur: dict[str, float] = {
            spec.isin: spec.fallback_eur_price for spec in IBKR_UCITS_EXECUTION_MAP.values()
        }


class _FakeIBClient:
    """Cliente ib_async simulado conectado a _FakeIBGatewayState."""

    def __init__(self, gw: _FakeIBGatewayState):
        self.gw = gw
        self._connected = False

    def connect(self, host: str, port: int, clientId: int = 10, timeout: float = 4.0, readonly: bool = False) -> None:
        self._connected = True

    def isConnected(self) -> bool:
        return self._connected

    def disconnect(self) -> None:
        self._connected = False

    def reqMarketDataType(self, _mkt_type: int) -> None:
        return None

    def managedAccounts(self) -> list[str]:
        return list(self.gw.accounts)

    def accountValues(self) -> list[_FakeAccountValue]:
        pos_mkt_val = sum(item.marketValue for item in self.gw.positions.values())
        net_liq = self.gw.cash + pos_mkt_val
        acct = self.gw.accounts[0] if self.gw.accounts else "DU000000"
        return [
            _FakeAccountValue(acct, "NetLiquidation", f"{net_liq:.2f}", self.gw.currency),
            _FakeAccountValue(acct, "TotalCashValue", f"{self.gw.cash:.2f}", self.gw.currency),
        ]

    def portfolio(self) -> list[_FakePortfolioItem]:
        return list(self.gw.positions.values())

    def openTrades(self) -> list[_FakeTrade]:
        return list(self.gw.open_trades)

    def cancelOrder(self, order: Any) -> None:
        self.gw.open_trades = [t for t in self.gw.open_trades if t.order is not order]

    def sleep(self, _secs: float) -> None:
        return None

    def qualifyContracts(self, contract: Any) -> list[_FakeContract]:
        isin = str(getattr(contract, "secId", "") or "")
        exch = str(getattr(contract, "exchange", "TGATE") or "TGATE")
        if isin in self.gw.smart_only_isins and exch != "SMART":
            return []
        matched = next((s for s in IBKR_UCITS_EXECUTION_MAP.values() if s.isin == isin), None)
        if matched is None:
            return []
        return [
            _FakeContract(
                symbol=matched.broker_symbol,
                localSymbol=matched.broker_symbol,
                secId=isin,
                exchange=exch,
                primaryExchange="IBIS",
                currency="EUR",
                conId=abs(hash(isin)) % 900000 + 100000,
            )
        ]

    def reqTickers(self, contract: Any) -> list[_FakeTicker]:
        isin = str(getattr(contract, "secId", "") or "")
        px = self.gw.prices_eur.get(isin, 0.0)
        if px <= 0:
            return []
        return [_FakeTicker(bid=round(px - 0.01, 4), ask=round(px + 0.01, 4), last=px, close=px)]

    def placeOrder(self, contract: Any, order: Any) -> _FakeTrade:
        if self.gw.reject_all_orders:
            return _FakeTrade(
                contract=contract,
                order=order,
                orderStatus=_FakeOrderStatus(status="Cancelled"),
                log=[
                    _FakeTradeLogEntry(
                        message="Error 10311, reqId 58: This order will be directly routed to GETTEX2. Direct routed orders may result in higher trade fees. Restriction is specified in Precautionary Settings of Global Configuration/API.",
                        errorCode=10311,
                    )
                ],
            )
        sym = str(getattr(contract, "symbol", "") or "")
        isin = str(getattr(contract, "secId", "") or "")
        action = str(getattr(order, "action", "BUY")).upper()
        qty = int(getattr(order, "totalQuantity", 0))
        lmt_px = float(getattr(order, "lmtPrice", 0.0))
        ref = str(getattr(order, "orderRef", ""))
        fill_px = self.gw.prices_eur.get(isin, lmt_px)
        comm = 1.25

        self.gw.placed_orders_log.append((action, sym, qty, lmt_px, ref))

        if action == "BUY":
            cost = qty * fill_px + comm
            self.gw.cash = round(self.gw.cash - cost, 2)
            prev = self.gw.positions.get(sym)
            new_qty = (prev.position if prev else 0.0) + qty
            avg_cost = (
                ((prev.position * prev.averageCost) + qty * fill_px) / new_qty if (prev and new_qty > 0) else fill_px
            )
            self.gw.positions[sym] = _FakePortfolioItem(
                contract=_FakeContract(symbol=sym, localSymbol=sym, secId=isin, currency="EUR", conId=101),
                position=new_qty,
                marketPrice=fill_px,
                marketValue=round(new_qty * fill_px, 2),
                averageCost=round(avg_cost, 4),
                unrealizedPNL=round((fill_px - avg_cost) * new_qty, 2),
            )
        else:
            proceeds = qty * fill_px - comm
            self.gw.cash = round(self.gw.cash + proceeds, 2)
            prev = self.gw.positions.get(sym)
            rem = (prev.position if prev else 0.0) - qty
            if rem <= 1e-6:
                self.gw.positions.pop(sym, None)
            elif prev is not None:
                prev.position = rem
                prev.marketPrice = fill_px
                prev.marketValue = round(rem * fill_px, 2)
                prev.unrealizedPNL = round((fill_px - prev.averageCost) * rem, 2)

        return _FakeTrade(
            contract=contract,
            order=order,
            orderStatus=_FakeOrderStatus(status="Filled", avgFillPrice=fill_px),
            fills=[_FakeFill(commissionReport=_FakeCommissionReport(commission=comm))],
        )


class TestIBKRBrokerAdapter(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmpdir, "data"), exist_ok=True)
        self.store = BotConfigStore(self.tmpdir)
        self.store.update_config({"broker_provider": "IBKR_PAPER", "allocated_capital_usd": 10000.0})
        self.latest_prices_usd = {
            "SPY": 580.0,
            "QQQ": 490.0,
            "GLD": 240.0,
            "TLT": 92.0,
            "USO": 75.0,
            "ZS": 1050.0,
            "BTC": 95000.0,
        }

    def tearDown(self) -> None:
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_fast_offline_fallback_and_status_safety(self) -> None:
        adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            tcp_probe=lambda _h, _p, _t: False,
            enable_yahoo_oracle=False,
        )
        ok, msg = adapter.test_connection()
        self.assertFalse(ok)
        self.assertIn("IB Gateway no responde", msg)

        snap = adapter.get_portfolio_snapshot()
        self.assertEqual(snap["positions"], [])

        exec_ok, orders, exec_msg = adapter.execute_target_weights(
            {"SPY": {"weight": 0.85, "direction": "LONG", "motor": "CORE_BULL"}},
            "Intento sin contenedor",
        )
        self.assertFalse(exec_ok)
        self.assertEqual(orders, [])
        self.assertIn("IB Gateway no responde", exec_msg)

    def test_timeout_during_ib_connect_handles_both_modes_cleanly(self) -> None:
        class _TimeoutIBClient:
            def connect(self, *_args, **_kwargs) -> None:
                raise TimeoutError()

            def isConnected(self) -> bool:
                return False

        for mode, expected_port in (("PAPER", "4002"), ("LIVE_REAL", "4001")):
            adapter = IBKRBrokerAdapter(
                self.store,
                self.latest_prices_usd,
                mode=mode,
                ib_factory=_TimeoutIBClient,
                tcp_probe=lambda _h, _p, _t: True,
                enable_yahoo_oracle=False,
            )
            ok, msg = adapter.test_connection()
            self.assertFalse(ok)
            self.assertIn("Desconectado de", msg)
            self.assertIn(expected_port, msg)

            exec_ok, orders, exec_msg = adapter.execute_target_weights(
                {"SPY": {"weight": 0.85, "direction": "LONG", "motor": "CORE_BULL"}},
                "Timeout handshake API",
            )
            self.assertFalse(exec_ok)
            self.assertEqual(orders, [])
            self.assertIn(expected_port, exec_msg)

    def test_paper_mode_blocks_real_u_account_and_live_mode_blocks_du_account(self) -> None:
        # 1. Modo PAPER conectado por error a una cuenta REAL U... -> BLOQUEO CRÍTICO
        gw_real = _FakeIBGatewayState(accounts=["U1234567"], cash_eur=10000.0)
        paper_adapter_wrong = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            ib_factory=lambda: _FakeIBClient(gw_real),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )
        ok_p, msg_p = paper_adapter_wrong.test_connection()
        self.assertFalse(ok_p)
        self.assertIn("BLOQUEO DE SEGURIDAD CRÍTICO", msg_p)

        exec_ok, orders, _ = paper_adapter_wrong.execute_target_weights(
            {"SPY": {"weight": 0.5, "direction": "LONG"}}, "Debe bloquearse"
        )
        self.assertFalse(exec_ok)
        self.assertEqual(orders, [])
        self.assertEqual(gw_real.placed_orders_log, [])

        # 2. Modo LIVE_REAL conectado por error a cuenta Paper DU... -> BLOQUEO DE ENTORNO
        gw_paper = _FakeIBGatewayState(accounts=["DU7654321"], cash_eur=10000.0)
        live_adapter_wrong = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="LIVE_REAL",
            ib_factory=lambda: _FakeIBClient(gw_paper),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )
        ok_l, msg_l = live_adapter_wrong.test_connection()
        self.assertFalse(ok_l)
        self.assertIn("BLOQUEO DE ENTORNO", msg_l)

        # 3. Modo PAPER con DU... y Modo LIVE_REAL con U... -> Ambos autorizados
        paper_ok = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            ib_factory=lambda: _FakeIBClient(gw_paper),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )
        self.assertTrue(paper_ok.test_connection()[0])

        live_ok = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="LIVE_REAL",
            ib_factory=lambda: _FakeIBClient(gw_real),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )
        self.assertTrue(live_ok.test_connection()[0])

    def test_isin_contract_qualification_and_venue_fallback(self) -> None:
        # Simular que OD7Z (Soja GB00B15KY542) requiere fallback de TGATE a SMART
        gw = _FakeIBGatewayState(smart_only_isins={"GB00B15KY542"})
        adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            ib_factory=lambda: _FakeIBClient(gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )
        diag = adapter.verify_ucits_contracts()
        self.assertTrue(diag["ok"])
        self.assertEqual(len(diag["contracts"]), len(IBKR_UCITS_EXECUTION_MAP))
        soja_entry = next(c for c in diag["contracts"] if c["isin"] == "GB00B15KY542")
        self.assertEqual(soja_entry["exchange"], "SMART")

    def test_whole_share_rebalance_sell_before_buy_and_m3_inverse_dxs3(self) -> None:
        gw = _FakeIBGatewayState(accounts=["DU7654321"], cash_eur=10000.0)
        adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            ib_factory=lambda: _FakeIBClient(gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )

        # Ciclo 1: 60% SPY (con stop ATR $562.60 = -3%), 20% QQQ, 25% BTC (capado a 15%)
        targets_c1 = {
            "SPY": {
                "weight": 0.60,
                "direction": "LONG",
                "motor": "M1_PULLBACK+CORE",
                "tactical_motor": "M1_PULLBACK",
                "stop_price": 562.60,
            },
            "QQQ": {"weight": 0.20, "direction": "LONG", "motor": "CORE_BULL"},
            "BTC": {"weight": 0.25, "direction": "LONG", "motor": "M4_CTA_TREND"},
        }
        ok1, orders1, _ = adapter.execute_target_weights(targets_c1, "Ciclo Inicial UCITS")
        self.assertTrue(ok1)
        self.assertEqual(len(orders1), 3)
        for o in orders1:
            self.assertEqual(o["currency"], "EUR")
            self.assertIsInstance(o["qty"], int)
            self.assertGreater(o["qty"], 0)

        # Verificar techo 15% BTC (BTCE @ 50.00 € -> floor(1500 / 50.00) = 30 títulos)
        btc_ord = next(o for o in orders1 if o["symbol"] == "BTCE")
        self.assertEqual(btc_ord["qty"], 30)

        # Verificar stop escalado a EUR en SPYL (~16.88 * 0.97 = 16.37 € y no $562.60)
        st1 = self.store.get_state()
        spyl_pos = next(p for p in st1["positions"] if p["broker_symbol"] == "SPYL")
        self.assertAlmostEqual(spyl_pos["stop_price"], round(16.88 * (562.60 / 580.0), 2), places=2)
        self.assertEqual(spyl_pos["internal_stop_price"], 562.60)

        # Ciclo 2: Rotación defensiva a M3_BEAR_SHORT (SHORT QQQ -> LONG DXS3) + GLD (PPFB)
        gw.placed_orders_log.clear()
        targets_c2 = {
            "QQQ": {
                "weight": 0.35,
                "direction": "SHORT",
                "motor": "M3_BEAR_SHORT",
                "stop_price": 504.70,  # +3% sobre $490
            },
            "GLD": {"weight": 0.40, "direction": "LONG", "motor": "M4_CTA_TREND"},
        }
        ok2, orders2, _ = adapter.execute_target_weights(targets_c2, "Rotación Crisis M3")
        self.assertTrue(ok2)

        # Todas las órdenes SELL deben haberse enviado ANTES que las BUY en cuenta Cash
        actions_seq = [entry[0] for entry in gw.placed_orders_log]
        first_buy_idx = actions_seq.index("BUY")
        for idx, act in enumerate(actions_seq):
            if act == "SELL":
                self.assertLess(idx, first_buy_idx)

        # Verificar que M3_BEAR_SHORT compró DXS3 (LU0322251520) en largo
        dxs3_ord = next(o for o in orders2 if o["symbol"] == "DXS3")
        self.assertEqual(dxs3_ord["side"], "BUY")
        self.assertEqual(dxs3_ord["isin"], "LU0322251520")

        # Botón de Pánico: liquidar todo a liquidez EUR
        ok_panic, msg_panic = adapter.close_all_positions("Test Pánico IBKR")
        self.assertTrue(ok_panic)
        self.assertIn("Cierre de emergencia", msg_panic)
        self.assertEqual(gw.positions, {})

    def test_dual_oracle_divergence_guard_blocks_corrupted_quote(self) -> None:
        gw = _FakeIBGatewayState(accounts=["DU7654321"], cash_eur=5000.0)
        # Simular precio anómalo en IBKR (20.50 € vs 16.88 € real en Yahoo -> >21% divergencia)
        gw.prices_eur["IE000XZSV718"] = 20.50
        adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            ib_factory=lambda: _FakeIBClient(gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=True,
        )
        with patch.object(adapter, "_fetch_yahoo_price_eur", return_value=16.88):
            ok, orders, _ = adapter.execute_target_weights(
                {"SPY": {"weight": 0.80, "direction": "LONG", "motor": "CORE_BULL"}},
                "Test Guardia Oráculo",
            )
        self.assertTrue(ok)
        self.assertEqual(orders, [])
        self.assertEqual(gw.placed_orders_log, [])
        logs = self.store.get_state()["logs"]
        self.assertTrue(any("GUARDIA DE ORÁCULO ACTIVADA" in entry["msg"] for entry in logs))

    def test_reconciliation_qty_key_and_spanish_tax_audit_on_ibkr_eur_ledger(self) -> None:
        # 1. Verificar conciliación con clave 'qty' (antes solo miraba 'shares')
        local_state = {
            "account": {"cash_usd": 5000.0, "total_equity_usd": 10000.0},
            "positions": [{"broker_symbol": "SPYL", "internal_symbol": "SPY", "qty": 100.0}],
            "logs": [],
        }
        broker_snap = {
            "account": {"cash_usd": 5000.0, "total_equity_usd": 10000.0},
            "positions": [
                {"broker_symbol": "SPYL", "internal_symbol": "SPY", "qty": 80.0},
                {"broker_symbol": "PPFB", "internal_symbol": "GLD", "qty": 10.0},
            ],
        }
        rec = StateReconciliationService.reconcile(local_state, broker_snap)
        self.assertFalse(rec.in_sync)
        issue_types = {d.issue_type for d in rec.discrepancies}
        self.assertIn("QTY_MISMATCH", issue_types)
        self.assertIn("GHOST_IN_BROKER", issue_types)

        # 2. Verificar auditoría fiscal AEAT sobre operaciones EUR + ISIN generadas por IBKR
        gw = _FakeIBGatewayState(accounts=["DU7654321"], cash_eur=55000.0)
        adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            ib_factory=lambda: _FakeIBClient(gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )
        adapter.execute_target_weights(
            {"SPY": {"weight": 0.20, "direction": "LONG", "motor": "M1_PULLBACK"}},
            "Compra SPYL",
        )
        # Subir cotización de SPYL de 16.88 € a 18.50 € y vender
        gw.prices_eur["IE000XZSV718"] = 18.50
        adapter.close_all_positions("Toma de beneficios")

        auditor = SpanishTaxAuditor(self.tmpdir, allow_network_fx=False)
        rep = auditor.audit_environment("PAPER")
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["summary"]["closed_lots_count"], 1)
        # 118 participaciones SPYL: (18.50 - 16.88) * 118 - (1.25 compra + 1.25 venta) = 188.66 € exactos
        self.assertAlmostEqual(rep["summary"]["gross_gains_eur"], 188.66, places=2)
        self.assertEqual(rep["renta_web_f2"]["by_isin"][0]["isin"], "IE000XZSV718")
        # Con >55.000 EUR en cuenta EUR, Modelo 720 debe marcarse obligatorio sin dividir por EUR/USD
        self.assertTrue(rep["modelo_720"]["required"])
        self.assertGreater(rep["modelo_720"]["current_equity_eur"], 55000.0)

    def test_controller_ibkr_actions_and_intraday_sentinel_eur_stop(self) -> None:
        # Cambiar proveedor a IBKR_LIVE sincroniza environment=LIVE_REAL automáticamente
        cfg_live = self.store.update_config({"broker_provider": "IBKR_LIVE"})
        self.assertEqual(cfg_live["environment"], "LIVE_REAL")
        cfg_paper = self.store.update_config({"broker_provider": "IBKR_PAPER"})
        self.assertEqual(cfg_paper["environment"], "PAPER")

        gw = _FakeIBGatewayState(accounts=["DU7654321"], cash_eur=10000.0)
        ctrl = LiveBotController(
            self.tmpdir,
            summary_data={},
            start_scheduler=False,
            enable_network_init=False,
        )
        ctrl.latest_prices.update(self.latest_prices_usd)

        fake_adapter = IBKRBrokerAdapter(
            ctrl.store,
            ctrl.latest_prices,
            mode="PAPER",
            ib_factory=lambda: _FakeIBClient(gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )
        with patch.object(ctrl, "_get_broker", return_value=fake_adapter):
            # Abrir posición táctica en SPYL con stop en $562.60 (-3% -> 16.37 €)
            fake_adapter.execute_target_weights(
                {
                    "SPY": {
                        "weight": 0.50,
                        "direction": "LONG",
                        "motor": "M1_PULLBACK",
                        "tactical_motor": "M1_PULLBACK",
                        "stop_price": 562.60,
                    }
                },
                "Apertura táctica SPYL",
            )
            # 1) A 16.80 € (> 16.37 €), el Centinela mantiene la posición intacta
            gw.prices_eur["IE000XZSV718"] = 16.80
            gw.positions["SPYL"].marketPrice = 16.80
            res_intact = ctrl.run_intraday_stop_sentinel(refresh_pulse=False)
            self.assertEqual(res_intact["triggered"], 0)

            # 2) Caída intradía a 16.20 € (<= 16.37 €): el Centinela dispara stop y traduce precio interno a escala USD (~$556)
            gw.prices_eur["IE000XZSV718"] = 16.20
            gw.positions["SPYL"].marketPrice = 16.20
            res_hit = ctrl.run_intraday_stop_sentinel(refresh_pulse=False)
            self.assertEqual(res_hit["triggered"], 1)
            self.assertGreater(res_hit["breached"][0]["internal_trigger_price"], 540.0)
            self.assertEqual(gw.positions, {})

    def test_verify_account_flat_and_preservation_of_external_assets(self) -> None:
        """Verifica que verify_account_flat detecta posiciones y que close_all_positions no toca activos ajenos."""
        gw = _FakeIBGatewayState(accounts=["U1234567"], cash_eur=25000.0)
        # Posición personal externa ajena a Aegis-Quant (Banco Santander ES0113211835)
        con_san = _FakeContract(symbol="SAN", localSymbol="SAN", secId="ES0113211835")
        gw.positions["SAN"] = _FakePortfolioItem(
            contract=con_san, position=500.0, marketPrice=4.50, marketValue=2250.0, averageCost=4.20
        )

        adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="LIVE_REAL",
            ib_factory=lambda: _FakeIBClient(gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )

        # 1. Con solo activos ajenos (SAN), verify_account_flat debe dar True para Aegis (0 posiciones Aegis)
        is_flat, msg, pos_cnt, ord_cnt = adapter.verify_account_flat()
        self.assertTrue(is_flat)
        self.assertEqual(pos_cnt, 0)
        self.assertEqual(ord_cnt, 0)

        # 2. Si hay una posición de Aegis-Quant (SPYL), verify_account_flat debe reportar False
        con_spyl = _FakeContract(symbol="SPYL", localSymbol="SPYL", secId="IE000XZSV718")
        gw.positions["SPYL"] = _FakePortfolioItem(
            contract=con_spyl, position=100.0, marketPrice=16.88, marketValue=1688.0, averageCost=16.50
        )
        is_flat2, msg2, pos_cnt2, ord_cnt2 = adapter.verify_account_flat()
        self.assertFalse(is_flat2)
        self.assertEqual(pos_cnt2, 1)
        self.assertIn("SPYL", msg2)

        # 3. close_all_positions debe liquidar SPYL pero PRESERVAR SAN intacto
        ok_panic, _ = adapter.close_all_positions("Cierre de pánico test")
        self.assertTrue(ok_panic)
        self.assertNotIn("SPYL", gw.positions)
        self.assertIn("SAN", gw.positions)
        self.assertEqual(gw.positions["SAN"].position, 500.0)

    def test_env_epoch_tactical_trade_adoption(self) -> None:
        """Verifica que señales tácticas con entry_date < env_epoch_date no se adoptan si no están en custodia."""
        ctrl = LiveBotController(
            self.tmpdir,
            summary_data={},
            start_scheduler=False,
            enable_network_init=False,
        )
        ctrl.latest_prices.update(self.latest_prices_usd)

        # Fijamos época al 2026-11-04
        ctrl.store.update_config({"env_epoch_date": "2026-11-04"})

        # Simulamos que compute_live_portfolio devuelve una señal vieja del 2026-10-30
        fake_live_res = {
            "targets": {
                "QQQ": {
                    "weight": 0.55,
                    "tactical_weight": 0.55,
                    "core_weight": 0.0,
                    "direction": "LONG",
                    "motor": "M1_PULLBACK",
                },
                "SPY": {
                    "weight": 0.45,
                    "tactical_weight": 0.0,
                    "core_weight": 0.45,
                    "direction": "LONG",
                    "motor": "CORE_BULL",
                },
            },
            "tactical": {
                "open_trades": [
                    {
                        "engine_id": "M1_PULLBACK",
                        "symbol": "QQQ",
                        "direction": "LONG",
                        "entry_date": "2026-10-30",
                        "weight_pct": 55.0,
                    }
                ],
                "target_weights": {"QQQ": 55.0, "SPY": 45.0},
            },
            "live_scan": {"vts_state": "CONTANGO"},
        }

        from aegis_quant.models.market_models import MarketBar

        bars = [
            MarketBar(
                date=f"2026-01-{(i % 28) + 1:02d}",
                open=500.0,
                high=505.0,
                low=495.0,
                close=500.0,
                adj_close=500.0,
                volume=1000,
            )
            for i in range(220)
        ]
        with (
            patch.object(ctrl.repo, "_read_cache", return_value=[b.__dict__ for b in bars]),
            patch(
                "aegis_quant.live.bot_controller.AegisPortfolioEngine.compute_live_portfolio",
                return_value=fake_live_res,
            ),
        ):
            targets = ctrl._evaluate_live_engine(refresh_remote=False)

        # La señal de QQQ del 2026-10-30 debe archivarse como unadopted y removerse de targets y open_trades
        self.assertEqual(len(ctrl.tactical_status_cache["open_trades"]), 0)
        self.assertEqual(len(ctrl.tactical_status_cache.get("unadopted_trades", [])), 1)
        ot = ctrl.tactical_status_cache["unadopted_trades"][0]
        self.assertTrue(ot.get("unadopted"))
        self.assertIn("2026-10-30 < 2026-11-04", ot.get("unadopted_reason", ""))
        self.assertNotIn("QQQ", targets)
        self.assertIn("SPY", targets)

    def test_ibkr_rejected_order_handling_and_reconciliation(self) -> None:
        """Verifica que ante una orden cancelada/rechazada por IBKR:
        1. Se registra en orders_history con status='REJECTED' y mensaje de error.
        2. Se guarda en last_rejected_orders.
        3. Se despacha alerta crítica a Signal móvil.
        4. Las señales tácticas sin custodia se purgan de open_trades a unadopted_trades.
        5. La acción DISMISS_REJECTED descarta el aviso.
        """
        gw = _FakeIBGatewayState(accounts=["DU7654321"], cash_eur=10000.0)
        gw.reject_all_orders = True

        adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            ib_factory=lambda: _FakeIBClient(gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )

        ctrl = LiveBotController(
            self.tmpdir,
            summary_data={},
            start_scheduler=False,
            enable_network_init=False,
        )
        ctrl.store = self.store
        ctrl.tactical_status_cache = {
            "open_trades": [
                {
                    "symbol": "QQQ",
                    "engine_id": "M5_VOL_CRUSH",
                    "entry_date": "2026-11-06",
                    "entry_price": 56.68,
                }
            ],
            "unadopted_trades": [],
        }

        # 1. Ejecutar orden que IBKR descarta
        with patch.object(ctrl, "_get_broker", return_value=adapter):
            ok, executed, msg = adapter.execute_target_weights(
                {"QQQ": {"weight": 0.45, "direction": "LONG", "motor": "M5_VOL_CRUSH", "reason": "Vol-Crush QQQ"}},
                "Test Rechazo IBKR",
            )
            self.assertFalse(ok)
            self.assertEqual(executed, [])

            state = self.store.get_state()
            self.assertEqual(len(state.get("last_rejected_orders", [])), 1)
            rej_order = state["last_rejected_orders"][0]
            self.assertEqual(rej_order["symbol"], "XNAS")
            self.assertEqual(rej_order["status"], "REJECTED")
            self.assertIn("10311", rej_order["error_message"])

            # 2. Despacho de alerta crítica móvil
            sent_alerts: list[str] = []
            with patch.object(ctrl, "_send_mobile_alert", side_effect=sent_alerts.append):
                ctrl._dispatch_rejected_order_alerts(state)
            self.assertEqual(len(sent_alerts), 1)
            self.assertIn("ALERTA CRÍTICA: Orden rechazada en Interactive Brokers", sent_alerts[0])
            self.assertIn("XNAS", sent_alerts[0])
            self.assertIn("M5_VOL_CRUSH", sent_alerts[0])

            # 3. Conciliación de señales tácticas: QQQ no está en custodia -> purgado de open_trades
            ctrl._reconcile_tactical_trades_with_positions(state)
            self.assertEqual(len(ctrl.tactical_status_cache["open_trades"]), 0)
            self.assertEqual(len(ctrl.tactical_status_cache["unadopted_trades"]), 1)
            self.assertTrue(ctrl.tactical_status_cache["unadopted_trades"][0]["unadopted"])

            # 4. Acción DISMISS_REJECTED
            res = ctrl.handle_action({"action": "DISMISS_REJECTED"})
            self.assertTrue(res["ok"])
            state_after = self.store.get_state()
            self.assertNotIn("last_rejected_orders", state_after)

    def test_ibkr_health_watchdog_alerts_after_grace_and_notifies_recovery(self) -> None:
        from unittest.mock import patch

        from aegis_quant.live.bot_controller import LiveBotController

        mock_summary = {"live_scan": {"regime": "BULL_QUIET_CONTANGO", "assets": []}}
        ctrl = LiveBotController(self.tmpdir, mock_summary, start_scheduler=False, enable_network_init=False)
        cfg = self.store.get_config()

        down_adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            tcp_probe=lambda _h, _p, _t: False,
            enable_yahoo_oracle=False,
        )
        ok_gw = _FakeIBGatewayState(accounts=["DU7654321"], cash_eur=10000.0)
        up_adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            ib_factory=lambda: _FakeIBClient(ok_gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )

        sent: list[str] = []
        base_ts = ctrl._ibkr_last_health_check + 305.0

        with patch.object(ctrl, "_send_mobile_alert", side_effect=sent.append):
            # t0: primera detección de caída -> inicia periodo de gracia (0 alertas)
            with patch.object(ctrl, "_get_broker", return_value=down_adapter):
                ctrl._check_ibkr_health_watchdog(cfg, now_ts=base_ts)
                self.assertEqual(sent, [])

                # t0 + 6 min (< 10 min gracia): sigue sin alertar (evita falsos positivos en Auto-Restart)
                ctrl._check_ibkr_health_watchdog(cfg, now_ts=base_ts + 360.0)
                self.assertEqual(sent, [])

                # t0 + 12 min (>= 10 min): alerta crítica única
                ctrl._check_ibkr_health_watchdog(cfg, now_ts=base_ts + 720.0)
                self.assertEqual(len(sent), 1)
                self.assertIn("ALERTA CONEXION IBKR", sent[0])

                # t0 + 20 min: no spamea dentro del cooldown de 6 h
                ctrl._check_ibkr_health_watchdog(cfg, now_ts=base_ts + 1200.0)
                self.assertEqual(len(sent), 1)

            # Recuperación de IBKR -> avisa restablecimiento
            with patch.object(ctrl, "_get_broker", return_value=up_adapter):
                ctrl._check_ibkr_health_watchdog(cfg, now_ts=base_ts + 1600.0)
                self.assertEqual(len(sent), 2)
                self.assertIn("CONEXION IBKR RESTABLECIDA", sent[1])

    def test_custody_alias_matching_egln_crudp_sxrc_prevents_duplicates_and_orphans(self) -> None:
        """Verifica resolución de custodia aunque IBKR devuelva symbol distinto al localSymbol y sin secId."""
        gw = _FakeIBGatewayState(accounts=["DU7654321"], cash_eur=5000.0)
        # GLD en custodia como symbol='EGLN', localSymbol='PPFB', secId='' (típico en ib.portfolio)
        gw.positions["EGLN"] = _FakePortfolioItem(
            contract=_FakeContract(symbol="EGLN", localSymbol="PPFB", secId="", currency="EUR", conId=257200855),
            position=30.0,
            marketPrice=68.70,
            marketValue=2061.0,
            averageCost=68.00,
        )
        # USO en custodia como symbol='CRUDP', localSymbol='OD7F', secId='' -> debe cerrarse al no estar en targets
        gw.positions["CRUDP"] = _FakePortfolioItem(
            contract=_FakeContract(symbol="CRUDP", localSymbol="OD7F", secId="", currency="EUR", conId=42921884),
            position=40.0,
            marketPrice=15.10,
            marketValue=604.0,
            averageCost=14.80,
        )

        adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            ib_factory=lambda: _FakeIBClient(gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )
        # Objetivo: ~27% GLD (~30 uds a 68.70 € sobre 7665 € total) -> no debe recomprar PPFB y debe vender OD7F
        ok, orders, _ = adapter.execute_target_weights(
            {"GLD": {"weight": 0.27, "direction": "LONG", "motor": "M4_CTA_TREND"}},
            "Reconciliación aliases UCITS",
        )
        self.assertTrue(ok)
        buy_syms = [o["symbol"] for o in orders if o["side"] == "BUY"]
        sell_syms = [o["symbol"] for o in orders if o["side"] == "SELL"]
        self.assertEqual(buy_syms, [])
        self.assertIn("OD7F", sell_syms)

    def test_cash_account_settled_cash_and_submitted_orders_not_in_fiscal_ledger(self) -> None:
        """Verifica que cuenta Cash respeta SettledCash y órdenes SUBMITTED no entran al ledger AEAT."""
        gw = _FakeIBGatewayState(accounts=["U1234567"], cash_eur=5000.0)

        class _CashSubmittedIBClient(_FakeIBClient):
            def accountValues(self) -> list[_FakeAccountValue]:
                return [
                    _FakeAccountValue("U1234567", "NetLiquidation", "5000.00", "EUR"),
                    _FakeAccountValue("U1234567", "TotalCashValue", "5000.00", "EUR"),
                    _FakeAccountValue("U1234567", "SettledCash", "200.00", "EUR"),
                    _FakeAccountValue("U1234567", "BuyingPower", "200.00", "EUR"),
                ]

            def placeOrder(self, contract: Any, order: Any) -> _FakeTrade:
                sym = str(getattr(contract, "symbol", "") or "")
                qty = int(getattr(order, "totalQuantity", 0))
                lmt_px = float(getattr(order, "lmtPrice", 0.0))
                self.gw.placed_orders_log.append((str(order.action), sym, qty, lmt_px, str(order.orderRef)))
                return _FakeTrade(
                    contract=contract,
                    order=order,
                    orderStatus=_FakeOrderStatus(status="Submitted", avgFillPrice=0.0),
                    fills=[],
                )

        adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="LIVE_REAL",
            ib_factory=lambda: _CashSubmittedIBClient(gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )
        with patch.object(adapter, "_wait_for_trade_ack", return_value="SUBMITTED"):
            ok, orders, msg = adapter.execute_target_weights(
                {"SPY": {"weight": 0.80, "direction": "LONG", "motor": "CORE_BULL"}},
                "Test Cash Settled + Submitted",
            )
        self.assertTrue(ok)
        # Solo debe pedir acciones dentro de SettledCash=200 EUR (200 - 2.50 reserve = 197.50 -> ~11 uds SPYL, no ~236!)
        self.assertEqual(len(gw.placed_orders_log), 1)
        self.assertLessEqual(gw.placed_orders_log[0][2], 12)
        # Al quedar SUBMITTED (no FILLED), no entra en executed_orders ni en ledger fiscal
        self.assertEqual(orders, [])
        self.assertIn("pendiente(s) en libro", msg)
        self.assertFalse(os.path.exists(self.store.get_ledger_path()))
        hist = self.store.get_state()["orders_history"]
        self.assertEqual(hist[0]["status"], "SUBMITTED")

    def test_ib_session_retries_with_adjacent_client_id_on_error_326_race(self) -> None:
        """Verifies _ib_session falls back to clientId + 1 when IB Gateway hasn't released primary clientId yet."""
        gw = _FakeIBGatewayState(accounts=["DU7654321"], cash_eur=5000.0)
        seen_cids: list[int] = []

        class _FlakyFirstConnectIBClient(_FakeIBClient):
            def connect(
                self, host: str, port: int, clientId: int = 1, timeout: float = 4.0, readonly: bool = False
            ) -> None:
                seen_cids.append(clientId)
                if len(seen_cids) == 1:
                    raise TimeoutError("Error 326: clientId already in use")
                super().connect(host, port, clientId=clientId, timeout=timeout, readonly=readonly)

        adapter = IBKRBrokerAdapter(
            self.store,
            self.latest_prices_usd,
            mode="PAPER",
            ib_factory=lambda: _FlakyFirstConnectIBClient(gw),
            tcp_probe=lambda _h, _p, _t: True,
            enable_yahoo_oracle=False,
        )
        ok, msg = adapter.test_connection()
        self.assertTrue(ok)
        self.assertIn("DU7654321", msg)
        self.assertEqual(seen_cids, [10, 11])


if __name__ == "__main__":
    unittest.main()
