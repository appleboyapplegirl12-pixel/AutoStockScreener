"""Unit tests for AutoStockScreener quant_analytics.py (stdlib unittest)."""

from __future__ import annotations

from datetime import date
import math
import unittest

from quant_analytics import (
    backtest_five_dim_universe,
    check_earnings_crush_risk,
    compute_hv_and_atr,
    compute_iv_hv_assessment,
    compute_market_regime,
    compute_options_walls_and_max_pain,
    compute_relative_strength,
    evaluate_candle_and_extension,
    evaluate_option_quote,
    is_duplicate_trade_date,
    update_signal_history,
)


class TestQuantAnalytics(unittest.TestCase):
    def test_option_quote_microstructure(self) -> None:
        tight_buy = evaluate_option_quote(bid=3.00, ask=3.20, last_price=3.18)
        self.assertEqual(tight_buy["midPrice"], 3.10)
        self.assertEqual(tight_buy["effectivePrice"], 3.10)
        self.assertEqual(tight_buy["liquidity"], "TIGHT")
        self.assertEqual(tight_buy["sideBias"], "BUY_LEAN")

        wide_sell = evaluate_option_quote(bid=0.40, ask=0.80, last_price=0.45)
        self.assertEqual(wide_sell["liquidity"], "WIDE")
        self.assertGreater(wide_sell["spreadPct"], 50.0)
        self.assertEqual(wide_sell["sideBias"], "SELL_LEAN")

    def test_iv_hv_valuation(self) -> None:
        cheap = compute_iv_hv_assessment(iv_pct=28.0, hv20_pct=30.0)
        self.assertEqual(cheap["ivVerdict"], "CHEAP")
        self.assertLess(cheap["ivHvRatio"], 1.10)

        exp = compute_iv_hv_assessment(iv_pct=68.0, hv20_pct=40.0)
        self.assertEqual(exp["ivVerdict"], "EXPENSIVE")
        self.assertIn("垂直價差", exp["strategyHint"])

    def test_earnings_crush_risk(self) -> None:
        ref = date(2026, 12, 18)
        hit = check_earnings_crush_risk("2027-01-15", "2027-01-08", ref)
        self.assertTrue(hit["crossesEarnings"])
        self.assertEqual(hit["daysToEarnings"], 21)
        self.assertIn("IV Crush", hit["earningsWarning"])

        safe = check_earnings_crush_risk("2026-12-26", "2027-01-08", ref)
        self.assertFalse(safe["crossesEarnings"])
        self.assertIsNone(safe["earningsWarning"])

    def test_walls_and_max_pain(self) -> None:
        call_oi = {95.0: 500, 100.0: 2000, 105.0: 8500, 110.0: 3000}
        put_oi = {90.0: 1500, 95.0: 7000, 100.0: 2200, 105.0: 400}
        res = compute_options_walls_and_max_pain(call_oi, put_oi, spot_price=100.0)
        self.assertEqual(res["callWall"], 105.0)
        self.assertEqual(res["putWall"], 95.0)
        self.assertEqual(res["maxPain"], 100.0)

    def test_candle_strength_and_extension(self) -> None:
        # Long upper wick fakeout: open=100, low=99, high=110, close=102 -> close_pos = 3/11 = 0.27 < 0.60
        wick = evaluate_candle_and_extension(100.0, 110.0, 99.0, 102.0, ema50_t=95.0)
        self.assertFalse(wick["isStrongClose"])
        self.assertFalse(wick["isOverextended"])

        # Strong breakout close, overextended > 15% above EMA50
        strong = evaluate_candle_and_extension(115.0, 122.0, 114.0, 121.0, ema50_t=100.0)
        self.assertTrue(strong["isStrongClose"])
        self.assertTrue(strong["isOverextended"])
        self.assertGreater(strong["ema50ExtPct"], 15.0)

    def test_hv_atr_regime_and_rs(self) -> None:
        # Uptrending benchmark series (250 bars)
        bench = [100.0 * (1.001 ** i) for i in range(250)]
        stock = [50.0 * (1.002 ** i) for i in range(250)]
        highs = [c * 1.015 for c in stock]
        lows = [c * 0.985 for c in stock]

        hv_atr = compute_hv_and_atr(highs, lows, stock)
        self.assertIsNotNone(hv_atr["hv20Pct"])
        self.assertIsNotNone(hv_atr["atr14"])
        self.assertLess(hv_atr["stopLoss"], stock[-1])

        regime = compute_market_regime(bench, "SPY", "S&P 500")
        self.assertEqual(regime["regime"], "BULL")

        bear_bench = [100.0 * (0.9985 ** i) for i in range(250)]
        self.assertEqual(compute_market_regime(bear_bench, "SPY", "S&P 500")["regime"], "BEAR")

        rs = compute_relative_strength(stock, bench, window=63)
        self.assertIsNotNone(rs)
        self.assertGreater(rs, 0.0)

    def test_backtest_five_dim_causal(self) -> None:
        # Construct synthetic 260-bar uptrend with a clean VCP breakout at bar 220
        n = 260
        closes = [100.0 + i * 0.2 for i in range(n)]
        opens = [c - 0.1 for c in closes]
        highs = [c + 0.3 for c in closes]
        lows = [c - 0.3 for c in closes]
        vols = [1000.0] * n

        # Flatten bars 200..219 into a tight base around 142
        for i in range(200, 220):
            closes[i] = 141.5
            opens[i] = 141.2
            highs[i] = 142.0
            lows[i] = 140.8
            vols[i] = 1000.0
        # Pre-3 days VCP contraction
        for i in range(217, 220):
            vols[i] = 600.0
        # Breakout bar at i=220 with strong close & 2.2x volume
        opens[220] = 142.0
        lows[220] = 141.8
        highs[220] = 146.5
        closes[220] = 146.0
        vols[220] = 2200.0
        # Post-breakout rally
        for i in range(221, n):
            closes[i] = 146.0 + (i - 220) * 0.6
            opens[i] = closes[i] - 0.2
            highs[i] = closes[i] + 0.3
            lows[i] = closes[i] - 0.3

        bt = backtest_five_dim_universe(
            {"TEST": {"open": opens, "high": highs, "low": lows, "close": closes, "volume": vols}}
        )
        self.assertTrue(bt["ok"])
        self.assertGreaterEqual(bt["totalSignals"], 1)
        self.assertEqual(bt["horizon10d"]["winRatePct"], 100.0)
        self.assertGreater(bt["horizon10d"]["avgReturnPct"], 0.0)

    def test_signal_history_and_holiday_guard(self) -> None:
        self.assertTrue(is_duplicate_trade_date("2026-12-18", "2026-12-18"))
        self.assertFalse(is_duplicate_trade_date("2026-12-17", "2026-12-18"))

        existing = [
            {
                "tradeDate": "2026-12-15",
                "ticker": "NVDA",
                "name": "NVIDIA",
                "source": "雷達二·機構大單",
                "entryClose": 120.0,
                "detail": "2027-01-15 $125C",
                "tvUrl": "https://www.tradingview.com/chart/?symbol=NASDAQ:NVDA",
            }
        ]
        updated = update_signal_history(
            existing_history=existing,
            trade_date="2026-12-18",
            new_entries=[
                {
                    "ticker": "AAPL",
                    "name": "Apple",
                    "source": "雷達一·五維共振",
                    "entryClose": 240.0,
                    "detail": "量比 2.1x",
                    "tvUrl": "https://www.tradingview.com/chart/?symbol=NASDAQ:AAPL",
                }
            ],
            latest_prices={"NVDA": 132.0, "AAPL": 240.0},
            max_dates=15,
        )
        self.assertEqual(len(updated), 2)
        nvda_rec = next(r for r in updated if r["ticker"] == "NVDA")
        self.assertEqual(nvda_rec["returnPct"], 10.0)
        self.assertEqual(nvda_rec["daysHeld"], 3)


if __name__ == "__main__":
    unittest.main()
