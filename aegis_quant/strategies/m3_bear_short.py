"""
Motor 3: Bear Market & Fast-Crisis Rally Short / Crisis Alpha Strategy
(aegis_quant/strategies/m3_bear_short.py).

Quantitative & Academic Foundation:
-----------------------------------
- Origin & Literature: Victor Sperandeo ('Trader Vic: Methods of a Wall Street Master'),
  Stan Weinstein ('Secrets For Profiting in Bull and Bear Markets'), and Mark Minervini.
- Core Hypothesis: During bear markets (Close < SMA200 with short-term trend broken:
  SMA20 < SMA50, Death Cross, or falling SMA200) or acute volatility-shock selloffs
  (Close < SMA50 under VIX/VIX3M Backwardation >= 1.00 and VIX >= 22), counter-trend
  relief rallies are driven by short-covering rather than institutional accumulation.
  Once overbought (RSI(2) > 80 / 3 up days in bear regime, or RSI(2) > 75 / 2 up days
  in backwardation crisis), upside momentum stalls at overhead supply and rolls over.
- Empirical Safety Filter: Direct panic-breakdown chasing is intentionally excluded, as
  2007-2026 empirical testing demonstrates negative expectancy due to violent short-covering
  squeezes on oversold candles.

Execution Parameters (Moderate Risk Profile):
- Direction: SHORT (mapped to UCITS -1x inverse ETF DXS3 in Cash accounts)
- Target Assets: SPY, QQQ
- Position Cap: 35% moderate risk cap in MetaLabelRiskManager (base conviction 0.90x)
- Stop Loss: 2.2x ATR(14) above entry price (min 1.5% distance)
- Profit Target: Close < SMA(5) or RSI(2) < 20
- Regime Exit: Close > SMA200 * 1.01 (BEAR_BOUNCE) or Close > SMA50 * 1.01 / VTS < 0.94 (CRISIS_BOUNCE)
- Max Holding Time: 10 trading sessions
"""

from aegis_quant.models.market_models import ClosedTrade, EnrichedBar, TradeSignal
from aegis_quant.strategies.base import BaseStrategy


class BearMarketShortStrategy(BaseStrategy):
    """
    Motor 3 (v2): Bear Market & Crisis Backwardation Short / Crisis Alpha (SHORT on SPY, QQQ).
    Generates non-correlated crisis alpha both in structural bear markets (2008, 2022) and
    in acute fast crashes before a lagging Death Cross forms (2018 Q4, 2020 COVID, 2025 Tariffs).
    """

    def __init__(self):
        super().__init__(
            engine_id="M3_BEAR_SHORT",
            engine_name="Motor 3: Bear & Crisis Rally Short / Crisis Alpha (SHORT)",
            category="crisis_short",
        )

    def _check_entry(self, b: EnrichedBar) -> tuple[bool, str, str]:
        """
        Evaluates bear-trend and fast-crisis backwardation bounce exhaustion conditions.

        Returns:
            (is_entry, mode_type ['BEAR_BOUNCE'|'CRISIS_BOUNCE'], entry_reason)
        """
        if b.atr14 <= 0:
            return False, "", ""

        # Regime 1: Bear market bounce exhaustion (no Death-Cross lag; activates once SMA20 < SMA50)
        in_bear_regime = (b.close < b.sma200 * 0.99) and (
            b.sma20 < b.sma50 or b.sma50 < b.sma200 or not b.sma200_rising
        )
        if in_bear_regime and b.vix_close > 18.0 and (b.rsi2 > 80.0 or b.up_streak >= 3):
            return (
                True,
                "BEAR_BOUNCE",
                f"Bear Rally Exhaustion: Close<SMA200 + SMA20<SMA50 + RSI(2)={b.rsi2:.1f} + VIX={b.vix_close:.1f}",
            )

        # Regime 2: Fast-crash backwardation dead-cat bounce (catches acute selloffs from highs)
        in_fast_crisis = (
            b.close < b.sma50 * 0.99
            and b.vts_ratio >= 1.00
            and b.vix_close >= 22.0
            and (b.rsi2 > 75.0 or b.up_streak >= 2)
        )
        if in_fast_crisis:
            return (
                True,
                "CRISIS_BOUNCE",
                f"Crisis Backwardation Bounce: Close<SMA50 + VTS={b.vts_ratio:.2f} + RSI(2)={b.rsi2:.1f}",
            )

        return False, "", ""

    def _calculate_stops(self, b: EnrichedBar) -> tuple[float, float]:
        """Calculates short stop loss price and percentage distance based on 2.2x ATR above close."""
        stop_price = b.close + 2.2 * b.atr14
        stop_dist_pct = max(1.5, ((stop_price - b.close) / b.close) * 100.0)
        return stop_price, stop_dist_pct

    def _check_exit(
        self, b: EnrichedBar, days: int, stop_price: float, mode: str, intraday_stops: bool = True
    ) -> tuple[bool, float, str]:
        """
        Checks exit conditions for short positions.

        Returns:
            (exit_flag, exit_price, exit_reason)
        """
        high_ref = b.high if intraday_stops else b.close
        if high_ref >= stop_price:
            exit_price = (stop_price if b.open < stop_price else b.open) if intraday_stops else b.close
            return True, exit_price, "Stop Loss Bajista ATR (2.2x)"

        if mode == "BEAR_BOUNCE" and b.close > b.sma200 * 1.01:
            return True, b.close, "Fin Regimen Bajista (Close > SMA200)"

        if mode == "CRISIS_BOUNCE" and (b.close > b.sma50 * 1.01 or b.vts_ratio < 0.94):
            return True, b.close, "Fin Crisis Backwardation (Close > SMA50 / VTS < 0.94)"

        if b.close < b.sma5 or b.rsi2 < 20.0:
            return True, b.close, f"Target Corto: Cierre < SMA(5) / RSI(2)={b.rsi2:.1f}"

        if days >= 10:
            return True, b.close, "Time Stop Corto: 10 sesiones"

        return False, b.close, ""

    def simulate(
        self,
        symbol: str,
        series: list[EnrichedBar],
        start_date: str = "2007-01-01",
        include_open: bool = False,
        intraday_stops: bool = True,
    ) -> list[ClosedTrade]:
        """Executes a chronological historical simulation of Motor 3."""
        trades: list[ClosedTrade] = []
        in_pos = False
        entry_idx = 0
        entry_bar: EnrichedBar | None = None
        stop_price = 0.0
        stop_dist_pct = 0.0
        max_high = 0.0
        entry_reason = ""
        mode = ""
        meta_conf = 1.0

        for i in range(205, len(series)):
            b = series[i]
            if b.date < start_date and not in_pos:
                continue

            if not in_pos:
                ok, m_type, reason = self._check_entry(b)
                if ok:
                    in_pos = True
                    entry_idx = i
                    entry_bar = b
                    mode = m_type
                    stop_price, stop_dist_pct = self._calculate_stops(b)
                    max_high = b.close
                    entry_reason = reason
                    meta_conf = self.compute_meta_confidence(b, "SHORT", 0.90)
            else:
                assert entry_bar is not None
                days = i - entry_idx
                if b.high > max_high:
                    max_high = b.high

                exit_flag, exit_price, exit_reason = self._check_exit(
                    b, days, stop_price, mode, intraday_stops=intraday_stops
                )
                if exit_flag:
                    raw_ret = ((entry_bar.close - exit_price) / entry_bar.close) * 100.0
                    mae = ((entry_bar.close - max_high) / entry_bar.close) * 100.0
                    trades.append(
                        ClosedTrade(
                            engine_id=self.engine_id,
                            engine_name=self.engine_name,
                            symbol=symbol,
                            direction="SHORT",
                            entry_date=entry_bar.date,
                            entry_price=round(entry_bar.close, 2),
                            exit_date=b.date,
                            exit_price=round(exit_price, 2),
                            days=days,
                            raw_ret_pct=round(raw_ret, 3),
                            mae_pct=round(min(0.0, mae), 3),
                            stop_distance_pct=round(stop_dist_pct, 3),
                            win=raw_ret > 0,
                            entry_reason=entry_reason,
                            exit_reason=exit_reason,
                            meta_confidence=meta_conf,
                            stop_price=round(stop_price, 2),
                        )
                    )
                    in_pos = False

        if include_open and in_pos and entry_bar is not None:
            trades.append(
                self.build_open_trade(
                    symbol=symbol,
                    direction="SHORT",
                    entry_bar=entry_bar,
                    last_bar=series[-1],
                    days=len(series) - 1 - entry_idx,
                    stop_distance_pct=stop_dist_pct,
                    entry_reason=entry_reason,
                    meta_confidence=meta_conf,
                    stop_price=stop_price,
                )
            )

        return trades

    def evaluate_live(self, symbol: str, series: list[EnrichedBar]) -> TradeSignal | None:
        """Evaluates today's bar for live short signal generation."""
        if len(series) < 205:
            return None
        b = series[-1]
        ok, _, reason = self._check_entry(b)
        if not ok:
            return None

        stop_p, stop_d = self._calculate_stops(b)
        return TradeSignal(
            engine_id=self.engine_id,
            engine_name=self.engine_name,
            symbol=symbol,
            direction="SHORT",
            date=b.date,
            entry_price=round(b.close, 2),
            stop_price=round(stop_p, 2),
            stop_distance_pct=round(stop_d, 2),
            target_description=f"Caida hacia SMA(5) ({b.sma5:.2f}) o RSI(2)<20",
            reason=reason,
            meta_confidence=self.compute_meta_confidence(b, "SHORT", 0.90),
        )
