"""Unit tests for AutoStockScreener quant_analytics.py (stdlib unittest)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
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
    parse_iso_date,
    update_signal_history,
    us_market_today,
)


class _FakeNaT(datetime):
    """Mimic pandas.NaT (subclasses datetime, NaT != NaT, .date() raises ValueError)."""

    def __eq__(self, other: object) -> bool:
        return False

    def __ne__(self, other: object) -> bool:
        return True

    def date(self) -> date:
        raise ValueError("NaTType does not support date")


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

        # NaN / Inf / None inputs must never emit NaN or Inf
        for args in [
            (100.0, 105.0, 99.0, float("nan"), 95.0),
            (100.0, float("inf"), 99.0, 102.0, 95.0),
            (100.0, 105.0, float("-inf"), 102.0, float("nan")),
            (100.0, 105.0, 99.0, 102.0, float("inf")),
            (None, 105.0, 99.0, 102.0, 0.0),
        ]:
            res = evaluate_candle_and_extension(*args)  # type: ignore[arg-type]
            self.assertTrue(math.isfinite(res["closePos"]))
            self.assertTrue(math.isfinite(res["ema50ExtPct"]))
            self.assertFalse(res["isOverextended"])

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

    def test_option_quote_edge_cases_and_crossed_quotes(self) -> None:
        # Crossed quote (bid > ask) with lastPrice: flagged CROSSED & illiquid, no fabricated mid
        crossed = evaluate_option_quote(bid=4.50, ask=3.20, last_price=3.80)
        self.assertTrue(crossed["isCrossed"])
        self.assertTrue(crossed["isIlliquid"])
        self.assertEqual(crossed["liquidity"], "CROSSED")
        self.assertIsNone(crossed["midPrice"])
        self.assertIsNone(crossed["spreadPct"])
        self.assertEqual(crossed["effectivePrice"], 3.80)
        self.assertEqual(crossed["priceSource"], "LAST")

        # Crossed quote with no lastPrice: effectivePrice must be 0.0 (never use crossed ask)
        crossed_no_lp = evaluate_option_quote(bid=4.50, ask=3.20, last_price=0.0)
        self.assertTrue(crossed_no_lp["isCrossed"])
        self.assertTrue(crossed_no_lp["isIlliquid"])
        self.assertEqual(crossed_no_lp["effectivePrice"], 0.0)
        self.assertEqual(crossed_no_lp["priceSource"], "NONE")

        # Phantom one-sided ask-only quote (bid=0, ask>0, lastPrice=0) -> rejected (effectivePrice=0.0)
        ask_only = evaluate_option_quote(bid=0.0, ask=5.00, last_price=0.0)
        self.assertFalse(ask_only["isCrossed"])
        self.assertTrue(ask_only["isIlliquid"])
        self.assertIsNone(ask_only["midPrice"])
        self.assertEqual(ask_only["effectivePrice"], 0.0)

        # After-hours missing bid/ask with positive lastPrice -> valid fallback
        after_hours = evaluate_option_quote(bid=None, ask=float("nan"), last_price=2.45)
        self.assertFalse(after_hours["isCrossed"])
        self.assertFalse(after_hours["isIlliquid"])
        self.assertIsNone(after_hours["midPrice"])
        self.assertIsNone(after_hours["spreadPct"])
        self.assertEqual(after_hours["liquidity"], "UNKNOWN")
        self.assertEqual(after_hours["effectivePrice"], 2.45)
        self.assertEqual(after_hours["priceSource"], "LAST")

        # Negative / inf / NaN / bool / string inputs never crash
        malformed = evaluate_option_quote(bid=-1.0, ask=float("inf"), last_price="bad")  # type: ignore[arg-type]
        self.assertEqual(malformed["effectivePrice"], 0.0)
        self.assertTrue(malformed["isIlliquid"])
        bool_in = evaluate_option_quote(bid=True, ask=True, last_price=False)  # type: ignore[arg-type]
        self.assertEqual(bool_in["effectivePrice"], 0.0)

        # Locked quote (bid == ask > 0): 0% spread, TIGHT, NEUTRAL lean
        locked = evaluate_option_quote(bid=2.50, ask=2.50, last_price=2.50)
        self.assertEqual(locked["spreadPct"], 0.0)
        self.assertEqual(locked["liquidity"], "TIGHT")
        self.assertEqual(locked["midPrice"], 2.50)
        self.assertFalse(locked["isIlliquid"])

        # Wide spread boundaries: 40% (>35% uses lastPrice, <=50% still not hard-illiquid) vs 66.7% (>50% illiquid)
        mid_wide = evaluate_option_quote(bid=1.60, ask=2.40, last_price=1.90)  # mid=2.0, spread=40.0%
        self.assertEqual(mid_wide["spreadPct"], 40.0)
        self.assertEqual(mid_wide["effectivePrice"], 1.90)
        self.assertEqual(mid_wide["priceSource"], "LAST")
        self.assertFalse(mid_wide["isIlliquid"])

        toxic_wide = evaluate_option_quote(bid=0.40, ask=0.80, last_price=0.45)  # spread=66.7% > 50%
        self.assertTrue(toxic_wide["isIlliquid"])

    def test_iv_hv_and_vol_defensive_guards(self) -> None:
        for iv_bad, hv_bad in [
            (None, 30.0),
            (30.0, None),
            (float("nan"), 30.0),
            (30.0, float("nan")),
            (float("inf"), 30.0),
            (30.0, float("inf")),
            (float("-inf"), 30.0),
            (0.0, 30.0),
            (-15.0, 30.0),
            (30.0, 0.0),
            (30.0, 1.0),
            (30.0, -20.0),
            (0.001, 30.0),  # ratio rounds to 0.0 -> must be UNKNOWN, never CHEAP
            (True, 30.0),
            ("bad", 30.0),
        ]:
            res = compute_iv_hv_assessment(iv_bad, hv_bad)  # type: ignore[arg-type]
            self.assertIsNone(res["ivHvRatio"], f"Expected None ratio for ({iv_bad!r}, {hv_bad!r})")
            self.assertEqual(res["ivVerdict"], "UNKNOWN")

        # Exact FAIR boundaries: 1.10 and 1.40
        self.assertEqual(compute_iv_hv_assessment(33.0, 30.0)["ivVerdict"], "FAIR")
        self.assertEqual(compute_iv_hv_assessment(42.0, 30.0)["ivVerdict"], "FAIR")
        self.assertEqual(compute_iv_hv_assessment(42.3, 30.0)["ivVerdict"], "EXPENSIVE")

        # compute_hv_and_atr must return None (never NaN/inf/crash) when series contains NaN/inf/None/0
        base = [100.0 + i * 0.2 for i in range(30)]
        for bad_val in (float("nan"), float("inf"), None, 0.0, -5.0):
            corrupt_c = list(base)
            corrupt_c[20] = bad_val  # type: ignore[assignment]
            hv_res = compute_hv_and_atr(base, base, corrupt_c)  # type: ignore[arg-type]
            self.assertIsNone(hv_res["hv20Pct"])
            if hv_res["atr14"] is not None:
                self.assertTrue(math.isfinite(hv_res["atr14"]))
            if hv_res["stopLoss"] is not None:
                self.assertTrue(math.isfinite(hv_res["stopLoss"]))

        # compute_options_walls_and_max_pain guards NaN/inf spot & OI
        bad_walls = compute_options_walls_and_max_pain({100.0: float("inf")}, {95.0: float("nan")}, float("nan"))
        self.assertIsNone(bad_walls["callWall"])
        self.assertIsNone(bad_walls["maxPain"])

    def test_earnings_date_parsing_timezones_and_boundaries(self) -> None:
        # Midnight UTC calendar timestamp stays on the same calendar date (no off-by-1 shift)
        self.assertEqual(parse_iso_date("2027-01-08T00:00:00Z"), date(2027, 1, 8))
        self.assertEqual(parse_iso_date(datetime(2027, 1, 8, 0, 0, tzinfo=timezone.utc)), date(2027, 1, 8))
        # Non-midnight UTC evening timestamp converts to US Eastern date (2027-01-09 01:30Z -> 2027-01-08 20:30 EST)
        self.assertEqual(parse_iso_date("2027-01-09T01:30:00Z"), date(2027, 1, 8))
        self.assertEqual(parse_iso_date(datetime(2027, 1, 9, 1, 30, tzinfo=timezone.utc)), date(2027, 1, 8))
        # Explicit Eastern offset & slash format
        self.assertEqual(parse_iso_date("2027-01-08T16:30:00-05:00"), date(2027, 1, 8))
        self.assertEqual(parse_iso_date("2027/01/08"), date(2027, 1, 8))
        # NaT, malformed, None, bool, numeric inputs return None cleanly
        for bad in (None, "", "NaT", "2027-01-08garbage", "not-a-date", True, 20270108, _FakeNaT(2027, 1, 1)):
            self.assertIsNone(parse_iso_date(bad), f"Expected None for {bad!r}")
        self.assertIsInstance(us_market_today(), date)

        ref = date(2026, 12, 18)
        # Boundary 1: earnings == ref_date (0 days) & expiry >= ref_date -> crosses
        same_day = check_earnings_crush_risk("2026-12-18", "2026-12-18", ref)
        self.assertTrue(same_day["crossesEarnings"])
        self.assertEqual(same_day["daysToEarnings"], 0)

        # Boundary 2: earnings == expiry -> crosses
        on_expiry = check_earnings_crush_risk("2027-01-08", "2027-01-08", ref)
        self.assertTrue(on_expiry["crossesEarnings"])

        # Boundary 3: earnings == expiry + 1 day -> does NOT cross
        after_expiry = check_earnings_crush_risk("2027-01-08", "2027-01-09", ref)
        self.assertFalse(after_expiry["crossesEarnings"])
        self.assertEqual(after_expiry["daysToEarnings"], 22)

        # Boundary 4: past earnings date -> suppressed cleanly
        past = check_earnings_crush_risk("2027-01-15", "2026-12-17", ref)
        self.assertFalse(past["crossesEarnings"])
        self.assertIsNone(past["earningsDate"])
        self.assertIsNone(past["daysToEarnings"])

        # Boundary 5: expired option (expiry < ref_date) -> never crosses
        expired_opt = check_earnings_crush_risk("2026-12-10", "2026-12-18", ref)
        self.assertFalse(expired_opt["crossesEarnings"])

        # Boundary 6: missing expiry still preserves earningsDate & daysToEarnings; datetime ref_date works
        no_exp = check_earnings_crush_risk(None, "2027-01-08", datetime(2026, 12, 18, 16, 0))
        self.assertFalse(no_exp["crossesEarnings"])
        self.assertEqual(no_exp["earningsDate"], "2027-01-08")
        self.assertEqual(no_exp["daysToEarnings"], 21)


if __name__ == "__main__":
    unittest.main()
