"""Regression tests for M3 SHORT/DXS3 custody reconciliation, post-fill lag, and stale SUBMITTED expiry."""

import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from aegis_quant.live.bot_controller import LiveBotController
from aegis_quant.live.config_store import BotConfigStore
from aegis_quant.live.ibkr_adapter import IBKRBrokerAdapter


def test_m3_qqq_short_reconciles_against_dxs3_custody_and_readopts_after_lag():
    """M3_BEAR_SHORT on QQQ must match DXS3 in IBKR custody and recover from temporary unadopted state."""
    with tempfile.TemporaryDirectory(prefix="aegis_dxs3_reconcile_") as tmpdir:
        ctrl = LiveBotController(tmpdir, {}, start_scheduler=False, enable_network_init=False)
        ctrl.tactical_status_cache = {
            "open_trades": [],
            "unadopted_trades": [
                {
                    "engine_id": "M3_BEAR_SHORT",
                    "symbol": "QQQ",
                    "direction": "SHORT",
                    "entry_date": "2026-11-30",
                    "weight_pct": 36.6,
                    "unadopted": True,
                    "unadopted_reason": "Orden rechazada o no ejecutada en bróker (custodia en 0).",
                },
                {
                    "engine_id": "M4_CTA_TREND",
                    "symbol": "ZS",
                    "direction": "LONG",
                    "entry_date": "2026-11-27",
                    "weight_pct": 40.0,
                    "unadopted": True,
                    "unadopted_reason": "Señal histórica inexistente en custodia real.",
                },
            ],
        }
        state_with_dxs3 = {
            "positions": [
                {
                    "internal_symbol": "SPY",
                    "broker_symbol": "DXS3",
                    "direction": "LONG",
                    "qty": 685.0,
                    "market_value_usd": 3687.35,
                }
            ]
        }

        ctrl._reconcile_tactical_trades_with_positions(state_with_dxs3)

        open_trades = ctrl.tactical_status_cache["open_trades"]
        unadopted = ctrl.tactical_status_cache["unadopted_trades"]
        assert len(open_trades) == 1
        assert open_trades[0]["engine_id"] == "M3_BEAR_SHORT"
        assert open_trades[0]["symbol"] == "QQQ"
        assert open_trades[0]["unadopted"] is False
        assert len(unadopted) == 1
        assert unadopted[0]["symbol"] == "ZS"


def test_stale_submitted_order_transitions_to_expired_on_snapshot():
    """A past DAY order left as SUBMITTED in orders_history must transition to EXPIRED when not open in IBKR."""
    with tempfile.TemporaryDirectory(prefix="aegis_expired_ord_") as tmpdir:
        store = BotConfigStore(tmpdir)
        state = store.get_state()
        state["orders_history"] = [
            {
                "time": "2026-11-27 21:55:26",
                "client_order_id": "AEGIS-20261127-M4CTATRE-OD7Z-BUY",
                "symbol": "OD7Z",
                "side": "BUY",
                "qty": 149,
                "status": "SUBMITTED",
                "reason": "Motor 4 breakout",
            }
        ]
        store.save_state(state)

        adapter = IBKRBrokerAdapter(store, {}, mode="PAPER")

        class _DummyIB:
            def accountValues(self):
                return [
                    SimpleNamespace(account="DUR1", tag="NetLiquidation", currency="EUR", value="10000.0"),
                    SimpleNamespace(account="DUR1", tag="TotalCashValue", currency="EUR", value="10000.0"),
                ]

            def portfolio(self):
                return []

            def openTrades(self):
                return []

        from contextlib import contextmanager

        @contextmanager
        def _fake_session(_cfg):
            yield _DummyIB(), "DUR1"

        with patch.object(adapter, "_ib_session", _fake_session):
            snap = adapter.get_portfolio_snapshot()

        assert snap["orders_history"][0]["status"] == "EXPIRED"
        assert "expirada en mercado" in snap["orders_history"][0]["reason"]


def test_evening_qualification_avoids_bvme_etf_and_routes_to_tgate():
    """During European evening hours, ZS (SMART->BVME.ETF) must proactively switch to an open evening venue (TGATE)."""
    with tempfile.TemporaryDirectory(prefix="aegis_ev_qual_") as tmpdir:
        store = BotConfigStore(tmpdir)
        adapter = IBKRBrokerAdapter(store, {}, mode="PAPER", enable_yahoo_oracle=False)
        from aegis_quant.live.ibkr_adapter import IBKR_UCITS_EXECUTION_MAP

        zs_spec = IBKR_UCITS_EXECUTION_MAP["ZS"]

        class _EveningIB:
            def qualifyContracts(self, c):
                exch = getattr(c, "exchange", "SMART")
                return [
                    SimpleNamespace(
                        conId=42922183,
                        symbol="SOYB",
                        localSymbol="OD7Q" if exch != "SMART" else "SOYB",
                        exchange=exch,
                        primaryExchange="BVME.ETF",
                        secId=zs_spec.isin,
                    )
                ]

            def reqContractDetails(self, c):
                exch = getattr(c, "exchange", "SMART")
                hrs = "20261201:0904-20261201:1840" if exch == "SMART" else "20261201:0730-20261201:2200"
                return [SimpleNamespace(minTick=0.0001, tradingHours=hrs)]

        with patch.object(adapter, "_is_european_evening_session", return_value=True):
            q_con, _ = adapter._qualify_ucits_contract(_EveningIB(), zs_spec, {"ibkr_exchange": "SMART"})

        assert q_con is not None
        assert q_con.exchange == "TGATE"


def test_warning_399_auto_reroutes_to_evening_venue_and_fills():
    """If an order hits Warning 399 (exchange closed), it must cancel and reroute to TGATE and fill."""
    with tempfile.TemporaryDirectory(prefix="aegis_w399_") as tmpdir:
        store = BotConfigStore(tmpdir)
        store.update_config({"broker_provider": "IBKR_PAPER", "allocated_capital_usd": 10000.0})
        adapter = IBKRBrokerAdapter(store, {"ZS": 1250.0}, mode="PAPER", enable_yahoo_oracle=False)

        cancelled_orders = []
        placed_exchanges = []

        class _W399IB:
            def accountValues(self):
                return [
                    SimpleNamespace(account="DU1", tag="NetLiquidation", currency="EUR", value="10000.0"),
                    SimpleNamespace(account="DU1", tag="TotalCashValue", currency="EUR", value="10000.0"),
                    SimpleNamespace(account="DU1", tag="SettledCash", currency="EUR", value="10000.0"),
                ]

            def portfolio(self):
                return []

            def openTrades(self):
                return []

            def qualifyContracts(self, c):
                exch = getattr(c, "exchange", "SMART")
                return [
                    SimpleNamespace(
                        conId=42922183,
                        symbol="SOYB",
                        localSymbol="OD7Q",
                        exchange=exch,
                        primaryExchange="IBIS2",
                        secId="GB00B15KY542",
                    )
                ]

            def reqTickers(self, _c):
                return [SimpleNamespace(bid=26.95, ask=27.00, last=26.98, close=26.98)]

            def cancelOrder(self, order):
                cancelled_orders.append(order)

            def sleep(self, _s):
                return None

            def placeOrder(self, contract, order):
                exch = getattr(contract, "exchange", "")
                placed_exchanges.append(exch)
                if exch == "SMART":
                    return SimpleNamespace(
                        contract=contract,
                        order=order,
                        orderStatus=SimpleNamespace(status="Submitted", avgFillPrice=0.0),
                        fills=[],
                        log=[
                            SimpleNamespace(
                                errorCode=399,
                                message="Warning 399: Your order will not be placed at the exchange until 2026-11-30 09:04:00 MET.",
                            )
                        ],
                    )
                return SimpleNamespace(
                    contract=contract,
                    order=order,
                    orderStatus=SimpleNamespace(status="Filled", avgFillPrice=27.00),
                    fills=[SimpleNamespace(commissionReport=SimpleNamespace(commission=1.50))],
                    log=[],
                )

        from contextlib import contextmanager

        @contextmanager
        def _fake_session(_cfg):
            yield _W399IB(), "DU1"

        with (
            patch.object(adapter, "_ib_session", _fake_session),
            patch.object(adapter, "_is_european_evening_session", return_value=False),
            patch("aegis_quant.live.ibkr_adapter.time.sleep", return_value=None),
        ):
            ok, orders, _ = adapter.execute_target_weights(
                {"ZS": {"weight": 0.40, "direction": "LONG", "motor": "M4_CTA_TREND"}},
                "Test W399 recovery",
            )

        assert ok is True
        assert placed_exchanges == ["SMART", "TGATE"]
        assert len(cancelled_orders) == 1
        assert len(orders) == 1
        assert orders[0]["status"] == "FILLED"


def test_error_201_insufficient_cash_trims_shares_and_retries():
    """BUY rejection with Error 201 must trim shares by 5% and retry once."""
    with tempfile.TemporaryDirectory(prefix="aegis_e201_") as tmpdir:
        store = BotConfigStore(tmpdir)
        store.update_config({"broker_provider": "IBKR_PAPER", "allocated_capital_usd": 10000.0})
        adapter = IBKRBrokerAdapter(store, {"SPY": 580.0}, mode="PAPER", enable_yahoo_oracle=False)

        attempted_qtys = []

        class _E201IB:
            def accountValues(self):
                return [
                    SimpleNamespace(account="DU1", tag="NetLiquidation", currency="EUR", value="10000.0"),
                    SimpleNamespace(account="DU1", tag="TotalCashValue", currency="EUR", value="10000.0"),
                    SimpleNamespace(account="DU1", tag="SettledCash", currency="EUR", value="10000.0"),
                ]

            def portfolio(self):
                return []

            def openTrades(self):
                return []

            def qualifyContracts(self, c):
                return [
                    SimpleNamespace(
                        conId=663368031,
                        symbol="SPYL",
                        localSymbol="SPYL",
                        exchange=getattr(c, "exchange", "SMART"),
                        primaryExchange="IBIS2",
                        secId="IE000XZSV718",
                    )
                ]

            def reqTickers(self, _c):
                return [SimpleNamespace(bid=15.00, ask=15.02, last=15.01, close=15.01)]

            def sleep(self, _s):
                return None

            def placeOrder(self, contract, order):
                qty = int(getattr(order, "totalQuantity", 0))
                attempted_qtys.append(qty)
                if len(attempted_qtys) == 1:
                    return SimpleNamespace(
                        contract=contract,
                        order=order,
                        orderStatus=SimpleNamespace(status="Cancelled", avgFillPrice=0.0),
                        fills=[],
                        log=[
                            SimpleNamespace(errorCode=201, message="Order rejected: Available funds are insufficient")
                        ],
                    )
                return SimpleNamespace(
                    contract=contract,
                    order=order,
                    orderStatus=SimpleNamespace(status="Filled", avgFillPrice=15.02),
                    fills=[SimpleNamespace(commissionReport=SimpleNamespace(commission=1.25))],
                    log=[],
                )

        from contextlib import contextmanager

        @contextmanager
        def _fake_session(_cfg):
            yield _E201IB(), "DU1"

        with (
            patch.object(adapter, "_ib_session", _fake_session),
            patch("aegis_quant.live.ibkr_adapter.time.sleep", return_value=None),
        ):
            ok, orders, _ = adapter.execute_target_weights(
                {"SPY": {"weight": 0.50, "direction": "LONG", "motor": "M1_PULLBACK"}},
                "Test E201 retry",
            )

        assert ok is True
        assert len(attempted_qtys) == 2
        assert attempted_qtys[1] < attempted_qtys[0]
        assert len(orders) == 1
        assert orders[0]["status"] == "FILLED"


def test_evening_oracle_and_bid_ask_crossing():
    """BUY must cross ask, SELL must cross bid, and evening oracle must allow 5% move while blocking 10%."""
    ticker = SimpleNamespace(bid=10.00, ask=10.10, last=10.05, close=10.05)
    assert IBKRBrokerAdapter._extract_ibkr_ticker_price(ticker, side="BUY") == 10.10
    assert IBKRBrokerAdapter._extract_ibkr_ticker_price(ticker, side="SELL") == 10.00
    assert IBKRBrokerAdapter._extract_ibkr_ticker_price(ticker, side="") == 10.05

    with tempfile.TemporaryDirectory(prefix="aegis_oracle_ev_") as tmpdir:
        store = BotConfigStore(tmpdir)
        adapter = IBKRBrokerAdapter(store, {}, mode="PAPER", enable_yahoo_oracle=True)
        from aegis_quant.live.ibkr_adapter import IBKR_UCITS_EXECUTION_MAP

        spec = IBKR_UCITS_EXECUTION_MAP["SPY"]

        class _TickIB:
            def __init__(self, px):
                self.px = px

            def reqTickers(self, _c):
                return [SimpleNamespace(bid=self.px, ask=self.px, last=self.px, close=self.px)]

        with (
            patch.object(adapter, "_fetch_yahoo_price_eur", return_value=100.0),
            patch.object(adapter, "_is_european_evening_session", return_value=True),
        ):
            px_5, _ = adapter.resolve_execution_price_eur(_TickIB(95.0), SimpleNamespace(), spec, side="BUY")
            px_10, note_10 = adapter.resolve_execution_price_eur(_TickIB(89.0), SimpleNamespace(), spec, side="BUY")

        assert px_5 == 95.0
        assert px_10 == 0.0
        assert "GUARDIA DE ORÁCULO" in note_10
