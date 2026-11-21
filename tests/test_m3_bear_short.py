"""
Unit Tests for Motor 3 (v2): Bear Market & Fast-Crisis Rally Short Strategy
(tests/test_m3_bear_short.py).
Tests:
  - Entry blocked in healthy bull market (Close > SMA50 in Contango).
  - Mode A (BEAR_BOUNCE): Early bear rally exhaustion (Close < SMA200, SMA20 < SMA50, no Death-Cross lag).
  - Mode B (CRISIS_BOUNCE): Fast-crash backwardation dead-cat bounce (Close < SMA50, VTS >= 1.00, VIX >= 22).
  - Oversold waterfall candles (RSI2 < 10) are never chased short.
  - Short stop loss above entry price (Close + 2.2 * ATR, min 1.5% distance).
  - Moderate risk sizing cap (35%) enforced by MetaLabelRiskManager.
  - Exits on ATR stop loss, BEAR_BOUNCE / CRISIS_BOUNCE regime normalization, SMA5/RSI2 target, and 10d time stop.
"""

import unittest

from aegis_quant.risk.meta_kelly_sizer import MetaLabelRiskManager
from aegis_quant.strategies.m3_bear_short import BearMarketShortStrategy
from tests.helpers import create_mock_bar


class TestBearMarketShortStrategy(unittest.TestCase):
    def setUp(self):
        self.strategy = BearMarketShortStrategy()

    def test_entry_blocked_in_bull_market(self):
        """When Close > SMA50 and Close > SMA200 in Contango, short engine must never trigger."""
        bar = create_mock_bar(close=500.0, sma50=480.0, sma200=450.0, rsi2=90.0, vts_ratio=0.90)
        ok, _, _ = self.strategy._check_entry(bar)
        self.assertFalse(ok)

    def test_entry_triggered_on_early_bear_rally_without_death_cross(self):
        """BEAR_BOUNCE triggers when Close < SMA200 and SMA20 < SMA50 even while SMA50 > SMA200."""
        bar = create_mock_bar(
            close=390.0,
            sma20=392.0,
            sma50=430.0,
            sma200=420.0,
            sma200_rising=True,
            rsi2=82.0,
            vix_close=21.0,
            vts_ratio=0.96,
            atr14=6.0,
        )
        ok, mode, reason = self.strategy._check_entry(bar)
        self.assertTrue(ok)
        self.assertEqual(mode, "BEAR_BOUNCE")
        self.assertIn("Bear Rally Exhaustion", reason)

    def test_entry_triggered_on_fast_crisis_backwardation_bounce(self):
        """CRISIS_BOUNCE triggers on dead-cat bounce under SMA50 during VIX/VIX3M Backwardation."""
        bar = create_mock_bar(
            close=310.0,
            sma20=318.0,
            sma50=325.0,
            sma200=305.0,
            sma200_rising=True,
            rsi2=78.0,
            up_streak=2,
            vix_close=32.0,
            vts_ratio=1.12,
            atr14=7.0,
        )
        ok, mode, reason = self.strategy._check_entry(bar)
        self.assertTrue(ok)
        self.assertEqual(mode, "CRISIS_BOUNCE")
        self.assertIn("Crisis Backwardation Bounce", reason)

    def test_waterfall_oversold_candle_not_chased_short(self):
        """Direct panic breakdown with crushed RSI(2) must not trigger short to avoid short-squeeze whipsaws."""
        bar = create_mock_bar(
            close=370.0,
            prev_low_20=375.0,
            sma20=385.0,
            sma50=395.0,
            sma200=420.0,
            sma200_rising=False,
            rsi2=4.0,
            up_streak=0,
            vix_close=34.0,
            vts_ratio=1.15,
            atr14=7.0,
        )
        ok, _, _ = self.strategy._check_entry(bar)
        self.assertFalse(ok)

    def test_short_stop_loss_above_entry(self):
        """For short positions, stop price is above the entry: Close + 2.2 * ATR."""
        bar = create_mock_bar(close=400.0, atr14=10.0)
        stop_p, stop_d = self.strategy._calculate_stops(bar)
        self.assertEqual(stop_p, 422.0)
        self.assertEqual(stop_d, 5.5)

    def test_moderate_risk_cap_on_m3_short_weight(self):
        """MetaLabelRiskManager caps M3_BEAR_SHORT position weight at 35% moderate risk limit."""
        rm = MetaLabelRiskManager(base_risk_pct=2.5, max_tactical_weight=0.55)
        w = rm.compute_tactical_weight(stop_distance_pct=2.0, meta_confidence=1.2, engine_id="M3_BEAR_SHORT")
        self.assertLessEqual(w, 0.35)
        self.assertEqual(w, 0.35)

    def test_exit_on_short_stop_loss(self):
        """Short exit triggers when bar High rises to or above stop price."""
        bar = create_mock_bar(high=425.0, close=420.0, open_px=415.0)
        exit_flag, exit_price, reason = self.strategy._check_exit(bar, days=2, stop_price=422.0, mode="BEAR_BOUNCE")
        self.assertTrue(exit_flag)
        self.assertEqual(exit_price, 422.0)
        self.assertIn("Stop Loss Bajista", reason)

    def test_exit_on_bounce_target(self):
        """Short exits when Close drops below SMA5 or RSI2 < 20."""
        bar = create_mock_bar(close=380.0, sma5=385.0, high=390.0, rsi2=18.0)
        exit_flag, exit_price, reason = self.strategy._check_exit(bar, days=2, stop_price=422.0, mode="BEAR_BOUNCE")
        self.assertTrue(exit_flag)
        self.assertEqual(exit_price, 380.0)
        self.assertIn("Target Corto", reason)

    def test_exit_crisis_bounce_on_vts_normalization(self):
        """CRISIS_BOUNCE exits early when VTS backwardation normalizes below 0.94."""
        bar = create_mock_bar(close=312.0, sma5=308.0, sma50=325.0, high=315.0, rsi2=55.0, vts_ratio=0.92)
        exit_flag, exit_price, reason = self.strategy._check_exit(bar, days=2, stop_price=330.0, mode="CRISIS_BOUNCE")
        self.assertTrue(exit_flag)
        self.assertEqual(exit_price, 312.0)
        self.assertIn("Fin Crisis Backwardation", reason)

    def test_exit_on_10_session_time_stop(self):
        """Short exits at 10-session time stop."""
        bar = create_mock_bar(close=392.0, sma5=390.0, sma50=410.0, sma200=420.0, high=395.0, rsi2=50.0)
        exit_flag, exit_price, reason = self.strategy._check_exit(bar, days=10, stop_price=422.0, mode="BEAR_BOUNCE")
        self.assertTrue(exit_flag)
        self.assertEqual(exit_price, 392.0)
        self.assertIn("10 sesiones", reason)


if __name__ == "__main__":
    unittest.main()
