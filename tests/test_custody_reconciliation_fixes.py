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
