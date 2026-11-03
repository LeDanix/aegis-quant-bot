"""
Tests Unitarios e Integrados de REQ-13: Arquitectura de Doble Contador y Centinela Intradía
(tests/test_dual_clock_sentinel.py).

Verifica:
  1. Ventana horaria estricta del Centinela (09:45–15:40 America/New_York, exclusión de subasta
     de apertura 09:30–09:44, fines de semana y festivos oficiales NYSE).
  2. Ejecución silenciosa sin órdenes ni spam cuando la cuenta está en liquidez o los stops están a salvo.
  3. Cierre inmediato por stop en posiciones LONG y SHORT (incluso bajo drawdown severo gracias a
     bypass_dd_guard_for_stop_exit=True) + emisión de alerta móvil 🔴 OPERACIÓN CERRADA.
  4. Liquidación parcial exclusiva del tramo táctico preservando intacto el tramo Core en ETFs compartidos
     (ej. SPY con M1_PULLBACK+CORE -> CORE_BULL).
  5. Conversión de escala ZS -> SOYB (/ 45.0) y cooldown anti-whipsaw el mismo día a las 15:55 NY.
  6. Diferenciación empírica en BaseStrategy.simulate(intraday_stops=True vs False) y despacho de los 2 relojes.
"""

import os
import tempfile
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from aegis_quant.indicators.quant_feature_engine import QuantFeatureEngine
from aegis_quant.live.bot_controller import LiveBotController
from aegis_quant.live.broker_adapter import LocalPaperBrokerAdapter
from aegis_quant.models.market_models import MarketBar
from aegis_quant.strategies.m1_pullback import SchermanPullbackStrategy


def _make_minimal_summary() -> dict:
    return {
        "live_scan": {
            "date": "2026-10-30",
            "vts_ratio": 0.90,
            "vts_state": "Contango",
            "core_allocation": {"SPY": 85.0, "QQQ": 15.0},
            "assets": [
                {"symbol": "SPY", "close": 580.0},
                {"symbol": "QQQ", "close": 500.0},
                {"symbol": "GLD", "close": 250.0},
                {"symbol": "TLT", "close": 92.0},
                {"symbol": "USO", "close": 74.0},
                {"symbol": "SOYB", "close": 23.0},
                {"symbol": "BTC", "close": 68000.0},
            ],
        }
    }


class TestDualClockSentinel(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.base_dir = self.tmpdir.name
        os.makedirs(os.path.join(self.base_dir, "data"), exist_ok=True)
        self.alerts_sent: list[str] = []

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _build_controller(self) -> LiveBotController:
        ctrl = LiveBotController(
            self.base_dir,
            _make_minimal_summary(),
            start_scheduler=False,
            enable_network_init=False,
        )
        ctrl._send_mobile_alert = lambda text: self.alerts_sent.append(text)
        return ctrl

    def test_req13_sentinel_window_respects_nyse_hours_and_skips_opening_noise(self) -> None:
        ny = ZoneInfo("America/New_York")

        # 1. Fin de semana (Sábado 2026-10-31 11:00 NY) -> Inactivo
        ok, reason = LiveBotController.is_sentinel_window_now(datetime(2026, 10, 31, 11, 0, tzinfo=ny))
        self.assertFalse(ok)
        self.assertIn("Sábado", reason)

        # 2. Festivo NYSE (Navidad 2026-12-25 11:00 NY) -> Inactivo
        ok, reason = LiveBotController.is_sentinel_window_now(datetime(2026, 12, 25, 11, 0, tzinfo=ny))
        self.assertFalse(ok)
        self.assertIn("Navidad", reason)

        # 3. Pre-apertura (Lunes 2026-11-02 09:15 NY) -> Inactivo
        ok, reason = LiveBotController.is_sentinel_window_now(datetime(2026, 11, 2, 9, 15, tzinfo=ny))
        self.assertFalse(ok)
        self.assertIn("Pre-apertura", reason)

        # 4. Ruido de apertura (09:30 y 09:44 NY) -> Filtrado deliberadamente
        ok_930, reason_930 = LiveBotController.is_sentinel_window_now(datetime(2026, 11, 2, 9, 30, tzinfo=ny))
        ok_944, _ = LiveBotController.is_sentinel_window_now(datetime(2026, 11, 2, 9, 44, tzinfo=ny))
        self.assertFalse(ok_930)
        self.assertFalse(ok_944)
        self.assertIn("09:45", reason_930)

        # 5. Ventana activa (09:45, 12:30 y 15:40 NY) -> Activo
        for h, m in [(9, 45), (12, 30), (15, 40)]:
            ok_act, desc_act = LiveBotController.is_sentinel_window_now(datetime(2026, 11, 2, h, m, tzinfo=ny))
            self.assertTrue(ok_act)
            self.assertIn("activa", desc_act)

        # 6. Cesión al Reloj Principal de Alfa (15:45 NY) y post-cierre (16:05 NY) -> Inactivo
        ok_1545, reason_1545 = LiveBotController.is_sentinel_window_now(datetime(2026, 11, 2, 15, 45, tzinfo=ny))
        ok_1605, _ = LiveBotController.is_sentinel_window_now(datetime(2026, 11, 2, 16, 5, tzinfo=ny))
        self.assertFalse(ok_1545)
        self.assertFalse(ok_1605)
        self.assertIn("15:55", reason_1545)

    def test_req13_sentinel_silent_when_cash_or_stops_intact(self) -> None:
        ctrl = self._build_controller()

        # Caso A: 100% en liquidez
        res_cash = ctrl.run_intraday_stop_sentinel(refresh_pulse=False)
        self.assertTrue(res_cash["ok"])
        self.assertEqual(res_cash["checked"], 0)
        self.assertEqual(res_cash["triggered"], 0)
        self.assertEqual(res_cash["orders_count"], 0)
        self.assertEqual(len(self.alerts_sent), 0)

        # Caso B: Posición táctica abierta en QQQ con stop a salvo (actual 496 > stop 485)
        ctrl.latest_prices["QQQ"] = 500.0
        broker = LocalPaperBrokerAdapter(ctrl.store, ctrl.latest_prices)
        ok, _, _ = broker.execute_target_weights(
            {
                "QQQ": {
                    "weight": 0.40,
                    "tactical_weight": 0.40,
                    "core_weight": 0.0,
                    "direction": "LONG",
                    "motor": "M1_PULLBACK",
                    "tactical_motor": "M1_PULLBACK",
                    "stop_price": 485.0,
                    "reason": "Entrada M1 al cierre 15:55 NY",
                }
            },
            reason_summary="Apertura Reloj 1",
        )
        self.assertTrue(ok)

        ctrl.latest_prices["QQQ"] = 496.0
        res_safe = ctrl.run_intraday_stop_sentinel(refresh_pulse=False)
        self.assertTrue(res_safe["ok"])
        self.assertEqual(res_safe["checked"], 1)
        self.assertEqual(res_safe["triggered"], 0)
        self.assertEqual(res_safe["orders_count"], 0)
        self.assertEqual(len(self.alerts_sent), 0)
        self.assertEqual(ctrl.store.get_state()["sentinel_last_check"]["result"], "Stops tácticos intactos")

    def test_req13_sentinel_closes_breached_long_and_short_stops_even_under_dd_breaker(self) -> None:
        ctrl = self._build_controller()
        ctrl.latest_prices["QQQ"] = 500.0
        ctrl.latest_prices["SPY"] = 500.0
        broker = LocalPaperBrokerAdapter(ctrl.store, ctrl.latest_prices)

        broker.execute_target_weights(
            {
                "QQQ": {
                    "weight": 0.35,
                    "tactical_weight": 0.35,
                    "core_weight": 0.0,
                    "direction": "LONG",
                    "motor": "M1_PULLBACK",
                    "tactical_motor": "M1_PULLBACK",
                    "stop_price": 485.0,
                    "reason": "M1 Long QQQ",
                },
                "SPY": {
                    "weight": 0.25,
                    "tactical_weight": 0.25,
                    "core_weight": 0.0,
                    "direction": "SHORT",
                    "motor": "M3_BEAR_SHORT",
                    "tactical_motor": "M3_BEAR_SHORT",
                    "stop_price": 515.0,
                    "reason": "M3 Short SPY",
                },
            },
            reason_summary="Apertura Dual",
        )

        # Forzar drawdown de cuenta superior al límite (-8%) para verificar que la salida
        # protectora por stop NUNCA queda bloqueada por el disyuntor de compras.
        st = ctrl.store.get_state()
        st["account"]["peak_equity_usd"] = 12500.0
        ctrl.store.save_state(st)

        # QQQ cae a 480 (<= 485 LONG stop) y SPY sube a 520 (>= 515 SHORT stop)
        ctrl.latest_prices["QQQ"] = 480.0
        ctrl.latest_prices["SPY"] = 520.0

        res = ctrl.run_intraday_stop_sentinel(refresh_pulse=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["checked"], 2)
        self.assertEqual(res["triggered"], 2)
        self.assertEqual(res["orders_count"], 2)

        final_state = ctrl.store.get_state()
        self.assertEqual(len(final_state["positions"]), 0)
        self.assertEqual(len(final_state["intraday_stops_triggered"]), 2)
        self.assertEqual(len(self.alerts_sent), 2)
        for alert in self.alerts_sent:
            self.assertIn("🔴", alert)
            self.assertIn("OPERACIÓN CERRADA", alert)

    def test_req13_sentinel_partial_close_preserves_core_tranche_on_shared_symbol(self) -> None:
        ctrl = self._build_controller()
        ctrl.latest_prices["SPY"] = 580.0
        broker = LocalPaperBrokerAdapter(ctrl.store, ctrl.latest_prices)

        # SPY compartido: 55% táctico M1 + 30% Core = 85% total
        broker.execute_target_weights(
            {
                "SPY": {
                    "weight": 0.85,
                    "tactical_weight": 0.55,
                    "core_weight": 0.30,
                    "direction": "LONG",
                    "motor": "M1_PULLBACK+CORE",
                    "tactical_motor": "M1_PULLBACK",
                    "stop_price": 570.0,
                    "reason": "M1 Pullback + Core",
                }
            },
            reason_summary="Apertura combinada",
        )

        # Desplome intradía a 564 (<= 570 stop táctico)
        ctrl.latest_prices["SPY"] = 564.0
        res = ctrl.run_intraday_stop_sentinel(refresh_pulse=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["triggered"], 1)
        self.assertEqual(res["orders_count"], 1)

        final_state = ctrl.store.get_state()
        self.assertEqual(len(final_state["positions"]), 1)
        spy_pos = final_state["positions"][0]
        self.assertEqual(spy_pos["broker_symbol"], "SPY")
        self.assertEqual(spy_pos["motor"], "CORE_BULL")
        self.assertEqual(spy_pos["tactical_motor"], "")
        self.assertEqual(spy_pos["stop_price"], 0.0)
        self.assertAlmostEqual(spy_pos["weight_pct"], 30.0, delta=1.5)

        # La venta parcial táctica emite 🔴 OPERACIÓN CERRADA en Signal
        self.assertEqual(len(self.alerts_sent), 1)
        self.assertIn("🔴", self.alerts_sent[0])
        self.assertIn("M1", self.alerts_sent[0])

    def test_req13_zs_soyb_scale_conversion_and_same_day_anti_whipsaw_cooldown(self) -> None:
        ctrl = self._build_controller()
        # ZS cotiza en centavos/bushel (~1035.0) y SOYB se valora como ZS / 45.0 ($23.00)
        ctrl.latest_prices["ZS"] = 1035.0
        broker = LocalPaperBrokerAdapter(ctrl.store, ctrl.latest_prices)

        # ZS tiene stop_price interno en 990.0 -> en SOYB equivale a 990 / 45 = $22.00
        broker.execute_target_weights(
            {
                "ZS": {
                    "weight": 0.25,
                    "tactical_weight": 0.25,
                    "core_weight": 0.0,
                    "direction": "LONG",
                    "motor": "M4_CTA_TREND",
                    "tactical_motor": "M4_CTA_TREND",
                    "stop_price": 990.0,
                    "reason": "M4 ruptura Donchian Soja",
                }
            },
            reason_summary="Apertura M4 ZS",
        )

        st_pos = ctrl.store.get_state()["positions"][0]
        self.assertEqual(st_pos["broker_symbol"], "SOYB")
        self.assertAlmostEqual(st_pos["stop_price"], 22.00, places=2)
        self.assertAlmostEqual(st_pos["internal_stop_price"], 990.0, places=2)

        # Cae ZS a 967.50 (SOYB = $21.50 <= $22.00) -> Centinela ejecuta salida y convierte trigger interno a 967.50
        ctrl.latest_prices["ZS"] = 967.50
        res = ctrl.run_intraday_stop_sentinel(refresh_pulse=False)
        self.assertEqual(res["triggered"], 1)
        self.assertAlmostEqual(res["breached"][0]["internal_trigger_price"], 967.50, places=2)

        # Cooldown anti-whipsaw el mismo día a las 15:55 NY:
        today_str = "2026-11-02"
        stops_today = [
            {"date": today_str, "symbol": "ZS", "motor": "M4_CTA_TREND"},
            {"date": today_str, "symbol": "SPY", "motor": "M1_PULLBACK"},
        ]
        live_res = {
            "targets": {
                "ZS": {
                    "weight": 0.25,
                    "tactical_weight": 0.25,
                    "core_weight": 0.0,
                    "tactical_motor": "M4_CTA_TREND",
                    "entry_date": today_str,
                },
                "SPY": {
                    "weight": 0.85,
                    "tactical_weight": 0.50,
                    "core_weight": 0.35,
                    "tactical_motor": "M1_PULLBACK",
                    "entry_date": today_str,
                },
            },
            "tactical": {
                "open_trades": [
                    {"symbol": "ZS", "entry_date": today_str, "engine_id": "M4_CTA_TREND"},
                    {"symbol": "SPY", "entry_date": today_str, "engine_id": "M1_PULLBACK"},
                ],
            },
        }
        LiveBotController._suppress_same_day_stopped_reentries(live_res, stops_today, today_str)

        self.assertNotIn("ZS", live_res["targets"])
        self.assertIn("SPY", live_res["targets"])
        self.assertEqual(live_res["targets"]["SPY"]["motor"], "CORE_BULL")
        self.assertAlmostEqual(live_res["targets"]["SPY"]["weight"], 0.35, places=4)
        self.assertEqual(len(live_res["tactical"]["open_trades"]), 0)

    def test_req13_dual_clock_vs_single_clock_simulation_and_scheduler_dispatch(self) -> None:
        # 1. Verificar diferenciación Dual-Clock (intraday_stops=True) vs Single-Clock (intraday_stops=False)
        bars: list[MarketBar] = []
        px = 100.0
        for idx in range(230):
            d_str = f"2025-{(idx // 28) + 1:02d}-{(idx % 28) + 1:02d}"
            px += 0.25
            bars.append(
                MarketBar(
                    date=d_str, open=px - 0.1, high=px + 2.5, low=px - 2.5, close=px, adj_close=px, volume=1_000_000
                )
            )

        # Tres velas de caída para disparar M1 el 2025-10-03 (entry=146.0, ATR~5, stop~133.5)
        for drop_i, drop_px in enumerate([155.0, 151.0, 146.0], start=1):
            bars.append(
                MarketBar(
                    date=f"2025-10-{drop_i:02d}",
                    open=drop_px + 2.0,
                    high=drop_px + 2.5,
                    low=drop_px - 0.5,
                    close=drop_px,
                    adj_close=drop_px,
                    volume=2_000_000,
                )
            )

        # Día siguiente: mecha bajista intradía (low=128 rompe 2.5*ATR stop), pero recupera al cierre (close=148.0)
        bars.append(
            MarketBar(
                date="2025-10-04",
                open=145.5,
                high=148.5,
                low=128.0,
                close=148.0,
                adj_close=148.0,
                volume=3_000_000,
            )
        )
        # Día posterior: reversión alcista por encima de SMA(5) al cierre (close=153.5)
        bars.append(
            MarketBar(
                date="2025-10-05",
                open=148.5,
                high=154.0,
                low=148.0,
                close=153.5,
                adj_close=153.5,
                volume=1_500_000,
            )
        )

        enriched = QuantFeatureEngine().enrich_series(bars)
        strat = SchermanPullbackStrategy()
        dual_trades = strat.simulate("SPY", enriched, "2025-09-15", intraday_stops=True)
        single_trades = strat.simulate("SPY", enriched, "2025-09-15", intraday_stops=False)

        self.assertEqual(len(dual_trades), 1)
        self.assertEqual(len(single_trades), 1)
        self.assertGreater(dual_trades[0].stop_price, 0.0)
        self.assertEqual(dual_trades[0].exit_date, "2025-10-04")
        self.assertIn("Stop Loss", dual_trades[0].exit_reason)
        self.assertEqual(single_trades[0].exit_date, "2025-10-05")

        # 2. Verificar despacho idempotente de los 2 relojes y contrato API RUN_SENTINEL_NOW / get_full_status
        ctrl = self._build_controller()
        calls: list[str] = []
        ctrl.run_intraday_stop_sentinel = lambda trigger_source="": (
            calls.append(f"SENTINEL:{trigger_source}") or {"ok": True}
        )  # type: ignore[method-assign]
        ctrl.run_scan_and_sync = lambda trigger_source="": calls.append(f"ALPHA:{trigger_source}") or {"ok": True}  # type: ignore[method-assign]

        ny = ZoneInfo("America/New_York")
        cfg = ctrl.store.get_config()

        # Slot 10:00 NY -> dispara Centinela una sola vez aunque el bucle evalúe 2 veces el mismo minuto
        ctrl._check_scheduled_clocks(cfg, datetime(2026, 11, 2, 10, 0, tzinfo=ny))
        ctrl._check_scheduled_clocks(cfg, datetime(2026, 11, 2, 10, 0, tzinfo=ny))
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].startswith("SENTINEL:"))

        # Reloj 1 a las 15:55 NY -> dispara Reloj Principal de Alfa una sola vez al día
        ctrl._check_scheduled_clocks(cfg, datetime(2026, 11, 2, 15, 55, tzinfo=ny))
        ctrl._check_scheduled_clocks(cfg, datetime(2026, 11, 2, 15, 55, tzinfo=ny))
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].startswith("ALPHA:"))

        # Contrato de telemetría en get_full_status
        status = ctrl.get_full_status(force_pulse=False)
        self.assertIn("sentinel", status)
        self.assertTrue(status["sentinel"]["enabled"])
        self.assertEqual(status["sentinel"]["interval_minutes"], 15)

    def test_req13_sentinel_ignores_zero_or_negative_prices_to_prevent_false_stop(self) -> None:
        """Guarda DEF-01: Si el feed devuelve 0.0 o negativo, el Centinela no debe disparar falso stop."""
        ctrl = self._build_controller()
        ctrl.latest_prices["SPY"] = 580.0
        broker = LocalPaperBrokerAdapter(ctrl.store, ctrl.latest_prices)
        broker.execute_target_weights(
            {
                "SPY": {
                    "weight": 0.50,
                    "tactical_weight": 0.50,
                    "direction": "LONG",
                    "motor": "M1_PULLBACK",
                    "tactical_motor": "M1_PULLBACK",
                    "stop_price": 570.0,
                    "reason": "M1 Pullback Test",
                }
            },
            reason_summary="Apertura Stop Test",
        )
        # Simular fallo de red donde el precio en vivo llega a 0.0
        ctrl.latest_prices["SPY"] = 0.0
        res = ctrl.run_intraday_stop_sentinel(refresh_pulse=False)
        self.assertTrue(res["ok"])
        self.assertEqual(res["triggered"], 0, "No debe disparar stop si el precio es 0.0")
        st = ctrl.store.get_state()
        self.assertEqual(len(st["positions"]), 1, "La posición debe mantenerse intacta")

    def test_req13_clock1_catchup_window_triggers_within_5_minutes_after_reboot(self) -> None:
        """Guarda DEF-02: Si el servidor se reinicia a las 15:56 o 15:58 NY, el reloj de Alfa debe ejecutarse."""
        ctrl = self._build_controller()
        calls: list[str] = []
        ctrl.run_scan_and_sync = lambda trigger_source="": calls.append(f"ALPHA:{trigger_source}") or {"ok": True}  # type: ignore[method-assign]
        ny = ZoneInfo("America/New_York")
        cfg = ctrl.store.get_config()

        # Servidor arranca a las 15:57 NY tras un corte de luz (15:55 ya pasó)
        ctrl._check_scheduled_clocks(cfg, datetime(2026, 11, 2, 15, 57, tzinfo=ny))
        self.assertEqual(len(calls), 1, "Debe ejecutar rebalanceo en la ventana catch-up")
        self.assertTrue(calls[0].startswith("ALPHA:"))

        # Una llamada posterior en el mismo día no debe re-ejecutar (idempotencia)
        ctrl._check_scheduled_clocks(cfg, datetime(2026, 11, 2, 15, 59, tzinfo=ny))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
