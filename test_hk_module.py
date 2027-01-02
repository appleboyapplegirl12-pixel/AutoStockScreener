"""Unit tests for AutoStockScreener HK module upgrades (screener.py).

Uses real pandas/numpy/bs4 when installed, and falls back to a minimal stdlib
compatibility shim so the suite also runs in zero-dependency local Python setups.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import math
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


def _install_stdlib_stubs_if_needed() -> bool:
    """Install lightweight stubs only if third-party deps are unavailable locally."""
    try:
        import bs4  # noqa: F401
        import numpy  # noqa: F401
        import pandas  # noqa: F401
        import requests  # noqa: F401
        import yfinance  # noqa: F401

        return False
    except ImportError:
        pass

    # --- numpy stub ---
    np_mod = types.ModuleType("numpy")
    np_mod.nan = float("nan")
    np_mod.inf = float("inf")
    np_mod.isnan = math.isnan
    np_mod.isinf = math.isinf
    np_mod.isfinite = math.isfinite
    sys.modules.setdefault("numpy", np_mod)

    # --- pandas stub ---
    pd_mod = types.ModuleType("pandas")

    class _ILoc:
        def __init__(self, seq):
            self._seq = seq

        def __getitem__(self, idx):
            if isinstance(idx, slice):
                return _Series(self._seq[idx])
            return self._seq[idx]

    class _EWM:
        def __init__(self, vals, span):
            self._vals = vals
            self._alpha = 2.0 / (span + 1.0)

        def mean(self):
            out = []
            prev = None
            for v in self._vals:
                if prev is None:
                    prev = float(v)
                else:
                    prev = self._alpha * float(v) + (1.0 - self._alpha) * prev
                out.append(prev)
            return _Series(out)

    class _Rolling:
        def __init__(self, vals, window):
            self._vals = vals
            self._window = window

        def mean(self):
            out = []
            for i in range(len(self._vals)):
                if i + 1 < self._window:
                    out.append(float("nan"))
                else:
                    chunk = self._vals[i + 1 - self._window : i + 1]
                    out.append(sum(chunk) / self._window)
            return _Series(out)

    class _Series:
        def __init__(self, vals):
            self._vals = list(vals)

        @property
        def iloc(self):
            return _ILoc(self._vals)

        @property
        def empty(self):
            return len(self._vals) == 0

        def __len__(self):
            return len(self._vals)

        def astype(self, typ):
            return _Series([typ(v) for v in self._vals])

        def ewm(self, span=50, adjust=False):
            return _EWM(self._vals, span)

        def rolling(self, window=200):
            return _Rolling(self._vals, window)

        def mean(self):
            if not self._vals:
                return float("nan")
            return sum(self._vals) / len(self._vals)

        def max(self):
            return max(self._vals)

        def min(self):
            return min(self._vals)

        def tail(self, n):
            return _Series(self._vals[-n:])

        def dropna(self):
            return _Series([v for v in self._vals if v is not None and not (isinstance(v, float) and math.isnan(v))])

        def replace(self, to_replace, value):
            bad = set(to_replace) if isinstance(to_replace, (list, tuple, set)) else {to_replace}
            return _Series([value if v in bad else v for v in self._vals])

        def tolist(self):
            return list(self._vals)

        def __mul__(self, other):
            o = other._vals if isinstance(other, _Series) else [other] * len(self._vals)
            return _Series([a * b for a, b in zip(self._vals, o)])

        def __ge__(self, threshold):
            return [v >= threshold for v in self._vals]

        def __getitem__(self, mask):
            if isinstance(mask, list) and mask and isinstance(mask[0], bool):
                return _Series([v for v, m in zip(self._vals, mask) if m])
            if isinstance(mask, list) and not mask:
                return _Series([])
            return self._vals[mask]

    class _DataFrame:
        def __init__(self, data, index=None):
            self._data = {k: list(v) for k, v in data.items()}
            self.columns = list(self._data.keys())
            n = len(next(iter(self._data.values()), []))
            self.index = list(index) if index is not None else list(range(n))

        @property
        def empty(self):
            return len(self) == 0

        def __len__(self):
            return len(self.index)

        def __getitem__(self, key):
            return _Series(self._data[key])

    class _Timestamp:
        def __init__(self, val):
            if isinstance(val, _Timestamp):
                self._dt = val._dt
            elif isinstance(val, datetime):
                self._dt = val
            elif isinstance(val, date):
                self._dt = datetime(val.year, val.month, val.day)
            else:
                self._dt = datetime.strptime(str(val)[:10], "%Y-%m-%d")

        def strftime(self, fmt):
            return self._dt.strftime(fmt)

        def normalize(self):
            return _Timestamp(self._dt.date())

        def date(self):
            return self._dt.date()

    def _to_numeric(series, errors="coerce"):
        out = []
        vals = series._vals if isinstance(series, _Series) else list(series)
        for v in vals:
            try:
                out.append(float(v))
            except Exception:
                out.append(float("nan"))
        return _Series(out)

    def _bdate_range(end, periods):
        end_dt = datetime.strptime(end, "%Y-%m-%d").date()
        res = []
        cur = end_dt
        while len(res) < periods:
            if cur.weekday() < 5:
                res.append(_Timestamp(cur))
            cur -= timedelta(days=1)
        res.reverse()
        return res

    pd_mod.DataFrame = _DataFrame
    pd_mod.Series = _Series
    pd_mod.Timestamp = _Timestamp
    pd_mod.to_numeric = _to_numeric
    pd_mod.bdate_range = _bdate_range
    pd_mod.notna = lambda v: v is not None and not (isinstance(v, float) and math.isnan(v))
    sys.modules.setdefault("pandas", pd_mod)

    # --- BeautifulSoup minimal table parser stub ---
    bs4_mod = types.ModuleType("bs4")

    class _Node:
        def __init__(self, tag, attrs=None):
            self.tag = tag
            self.attrs = dict(attrs or {})
            self.children = []
            self.text_parts = []

        def get_text(self, strip=False):
            txt = "".join(self.text_parts + [c.get_text(strip=False) for c in self.children])
            return txt.strip() if strip else txt

        def find_all(self, name, attrs=None):
            targets = set(name) if isinstance(name, (list, tuple, set)) else {name}
            out = []
            for child in self.children:
                if child.tag in targets:
                    if not attrs or all(
                        (v in child.attrs.get(k, "").split() if k == "class" else child.attrs.get(k) == v)
                        for k, v in attrs.items()
                    ):
                        out.append(child)
                out.extend(child.find_all(name, attrs))
            return out

        def find(self, name, attrs=None):
            found = self.find_all(name, attrs)
            return found[0] if found else None

    class _SimpleHTMLParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.root = _Node("document")
            self.stack = [self.root]

        def handle_starttag(self, tag, attrs):
            node = _Node(tag.lower(), attrs)
            self.stack[-1].children.append(node)
            self.stack.append(node)

        def handle_endtag(self, tag):
            if len(self.stack) > 1:
                self.stack.pop()

        def handle_data(self, data):
            self.stack[-1].text_parts.append(data)

    def _beautiful_soup(markup, _parser="html.parser"):
        p = _SimpleHTMLParser()
        p.feed(markup)
        return p.root

    bs4_mod.BeautifulSoup = _beautiful_soup
    sys.modules.setdefault("bs4", bs4_mod)

    # --- requests & yfinance stubs ---
    sys.modules.setdefault("requests", types.ModuleType("requests"))
    sys.modules.setdefault("yfinance", types.ModuleType("yfinance"))
    return True


_USING_STUBS = _install_stdlib_stubs_if_needed()

import pandas as pd  # noqa: E402
import screener  # noqa: E402


def _make_five_dim_df(
    n: int = 230,
    base_price: float = 100.0,
    base_vol: float = 100_000.0,
    breakout_vol: float = 250_000.0,
) -> pd.DataFrame:
    """Build a deterministic 230-bar OHLCV DataFrame whose last bar satisfies all 5 dimensions."""
    dates = pd.bdate_range(end="2026-12-23", periods=n)
    closes = [base_price + i * 0.25 for i in range(n)]
    opens = [c - 0.10 for c in closes]
    highs = [c + 0.30 for c in closes]
    lows = [c - 0.30 for c in closes]
    vols = [base_vol] * n

    # Flat base over previous 20 bars (indices -21 .. -2)
    base_lvl = closes[-22]
    for i in range(n - 21, n - 1):
        closes[i] = base_lvl
        opens[i] = base_lvl - 0.10
        highs[i] = base_lvl + 0.40
        lows[i] = base_lvl - 0.40
        vols[i] = base_vol

    # Pre-3 days VCP contraction (indices -4 .. -2)
    for i in range(n - 4, n - 1):
        vols[i] = base_vol * 0.55

    # Breakout bar (last bar): strong close above 20d high, volume >= 1.5x avg
    opens[-1] = base_lvl + 0.20
    lows[-1] = base_lvl + 0.10
    highs[-1] = base_lvl + 4.20
    closes[-1] = base_lvl + 4.00
    vols[-1] = breakout_vol

    return pd.DataFrame(
        {
            "Open": opens,
            "High": highs,
            "Low": lows,
            "Close": closes,
            "Volume": vols,
        },
        index=dates,
    )


def _make_bear_breakdown_df(
    n: int = 230,
    start_price: float = 200.0,
    base_vol: float = 400_000.0,
    breakdown_vol: float = 700_000.0,
    long_lower_wick: bool = False,
    break_prev_low: bool = True,
) -> pd.DataFrame:
    """Build a deterministic 230-bar downtrending OHLCV DataFrame whose last bar tests bear breakdown."""
    dates = pd.bdate_range(end="2026-12-23", periods=n)
    # Steady downtrend so Close < EMA50 < SMA200
    closes = [start_price - i * 0.45 for i in range(n)]
    opens = [c + 0.15 for c in closes]
    highs = [c + 0.35 for c in closes]
    lows = [c - 0.35 for c in closes]
    vols = [base_vol] * n

    # Flat support base over previous 20 bars (indices -21 .. -2)
    base_lvl = closes[-22]
    for i in range(n - 21, n - 1):
        closes[i] = base_lvl
        opens[i] = base_lvl + 0.10
        highs[i] = base_lvl + 0.40
        lows[i] = base_lvl - 0.40
        vols[i] = base_vol

    # Breakdown bar (last bar)
    opens[-1] = base_lvl - 0.10
    highs[-1] = base_lvl + 0.10
    if long_lower_wick:
        # Fake breakdown with long lower wick: close_pos = (close - low) / (high - low) > 0.40
        closes[-1] = base_lvl - 1.50
        lows[-1] = base_lvl - 6.00  # close_pos = 4.5 / 6.1 = 0.74 > 0.40
    elif break_prev_low:
        # Clean bearish breakdown closing near the low: close_pos <= 0.40
        closes[-1] = base_lvl - 3.60
        lows[-1] = base_lvl - 4.00  # close_pos = 0.4 / 4.1 = 0.097 <= 0.40
    else:
        # Does not close below prior 20-day low (base_lvl - 0.40)
        closes[-1] = base_lvl - 0.30
        lows[-1] = base_lvl - 0.35
    vols[-1] = breakdown_vol

    return pd.DataFrame(
        {
            "Open": opens,
            "High": highs,
            "Low": lows,
            "Close": closes,
            "Volume": vols,
        },
        index=dates,
    )


class TestHkModuleUpgrades(unittest.TestCase):
    def test_normalize_hk_ticker(self) -> None:
        self.assertEqual(screener._normalize_hk_ticker("700"), "0700.HK")
        self.assertEqual(screener._normalize_hk_ticker("0700"), "0700.HK")
        self.assertEqual(screener._normalize_hk_ticker("00700.hk"), "0700.HK")
        self.assertEqual(screener._normalize_hk_ticker("HKEX:5"), "0005.HK")
        self.assertEqual(screener._normalize_hk_ticker("12345.HK"), "12345.HK")
        self.assertIsNone(screener._normalize_hk_ticker("AAPL"))
        self.assertIsNone(screener._normalize_hk_ticker("0"))
        self.assertIsNone(screener._normalize_hk_ticker(""))

    def test_get_hk_universe_merges_and_deduplicates_local_extra_and_wiki(self) -> None:
        fake_wiki_html = """
        <html><body>
        <table class="wikitable">
          <tr><th>Ticker</th><th>Name</th></tr>
          <tr><td>0700</td><td>Tencent Duplicate</td></tr>
          <tr><td>0011</td><td>Hang Seng Bank</td></tr>
        </table>
        </body></html>
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            extra_path = os.path.join(tmpdir, "hk_extra_universe.json")
            with open(extra_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "700": "騰訊重複",
                        "0011.HK": "恒生銀行",
                        "23": "東亞銀行",
                        "HKEX:9880": "優必選",
                        "INVALID": "應被略過",
                    },
                    f,
                    ensure_ascii=False,
                )

            with patch.object(screener, "_http_get_with_retry", return_value=fake_wiki_html):
                uni = screener.get_hk_universe(extra_universe_path=extra_path)

            self.assertEqual(uni["0700.HK"], ("騰訊控股", "HKEX"))
            self.assertEqual(uni["0011.HK"], ("Hang Seng Bank", "HKEX"))
            self.assertEqual(uni["0023.HK"], ("東亞銀行", "HKEX"))
            self.assertEqual(uni["9880.HK"], ("優必選", "HKEX"))
            self.assertNotIn("INVALID", uni)

            # Verify nested metadata dict format (docs/data/hk_extra_universe.json schema)
            extra_path_meta = os.path.join(tmpdir, "hk_extra_meta.json")
            with open(extra_path_meta, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "_comment": "sample",
                        "stocks": {
                            "0992.HK": {"name": "聯想集團", "sector": "科技硬體", "stockConnect": True},
                            "0014.HK": {"name": "希慎興業", "sector": "地產", "stockConnect": True},
                        },
                    },
                    f,
                    ensure_ascii=False,
                )
            with patch.object(screener, "_http_get_with_retry", return_value=None):
                uni_meta = screener.get_hk_universe(extra_universe_path=extra_path_meta)
            self.assertEqual(uni_meta["0992.HK"], ("聯想集團", "HKEX"))
            self.assertEqual(uni_meta["0014.HK"], ("希慎興業", "HKEX"))

            # Verify default project docs/data/hk_extra_universe.json loads cleanly
            with patch.object(screener, "_http_get_with_retry", return_value=None):
                uni_default = screener.get_hk_universe()
            self.assertIn("0992.HK", uni_default)
            self.assertIn("1024.HK", uni_default)
            self.assertIn("6618.HK", uni_default)

            extra_path_list = os.path.join(tmpdir, "hk_extra_list.json")
            with open(extra_path_list, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "stocks": [
                            {"code": "0014", "name": "希慎興業"},
                            "0041.HK",
                        ]
                    },
                    f,
                    ensure_ascii=False,
                )
            with patch.object(screener, "_http_get_with_retry", return_value=None):
                uni2 = screener.get_hk_universe(extra_universe_path=extra_path_list)
            self.assertEqual(uni2["0014.HK"], ("希慎興業", "HKEX"))
            self.assertEqual(uni2["0041.HK"], ("0041.HK", "HKEX"))

            with patch.object(screener, "_http_get_with_retry", return_value=None):
                uni3 = screener.get_hk_universe(extra_universe_path=os.path.join(tmpdir, "missing.json"))
            self.assertEqual(len(uni3), len(screener.HK_MAJOR_STOCKS))

    def test_five_dimensions_preserved_and_optional_turnover_threshold(self) -> None:
        df = _make_five_dim_df(base_price=100.0, base_vol=100_000.0, breakout_vol=250_000.0)

        res_default = screener.check_five_dimensions(df)
        self.assertIsNotNone(res_default)
        self.assertEqual(len(res_default), 7)

        res_pass = screener.check_five_dimensions(df, min_avg_turnover_20d=10_000_000.0)
        self.assertIsNotNone(res_pass)

        res_fail = screener.check_five_dimensions(df, min_avg_turnover_20d=50_000_000.0)
        self.assertIsNone(res_fail)

    def test_compute_hk_liquidity_metrics_and_export_snapshot(self) -> None:
        high_df = _make_five_dim_df(base_price=400.0, base_vol=200_000.0, breakout_vol=400_000.0)
        low_df = _make_five_dim_df(base_price=5.0, base_vol=50_000.0, breakout_vol=100_000.0)

        liq_high = screener.compute_hk_liquidity_metrics(high_df)
        self.assertEqual(liq_high["liquidityTier"], "HIGH")
        self.assertEqual(liq_high["liquidityLabelZh"], "高流動性")
        self.assertTrue(liq_high["passesLiquidity"])
        self.assertGreater(liq_high["avgTurnover20d"], 50_000_000.0)

        liq_low = screener.compute_hk_liquidity_metrics(low_df, min_avg_turnover_20d=10_000_000.0)
        self.assertEqual(liq_low["liquidityTier"], "LOW")
        self.assertFalse(liq_low["passesLiquidity"])

        c1 = screener.StockCandidate(
            ticker="0700.HK",
            display_code="0700",
            name="騰訊控股",
            close=float(high_df["Close"].iloc[-1]),
            pct_change=3.2,
            vol_ratio=2.1,
            tv_url="https://www.tradingview.com/chart/?symbol=HKEX:700",
            trade_date="2026-12-23",
            stop_loss=float(high_df["Close"].iloc[-1]) * 0.95,
            hk_option_guide=screener.build_hk_option_guidance("0700.HK", 450.0, date(2026, 12, 28)),
        )
        c2 = screener.StockCandidate(
            ticker="1199.HK",
            display_code="1199",
            name="中遠海運港口",
            close=float(low_df["Close"].iloc[-1]),
            pct_change=2.5,
            vol_ratio=1.8,
            tv_url="https://www.tradingview.com/chart/?symbol=HKEX:1199",
            trade_date="2026-12-23",
            stop_loss=float(low_df["Close"].iloc[-1]) * 0.96,
            hk_option_guide=screener.build_hk_option_guidance("1199.HK", 55.0, date(2026, 12, 28)),
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            payload_all = screener.export_hk_dashboard_snapshot(
                trade_date="2026-12-23",
                scanned_count=225,
                candidates=[c1, c2],
                market_regime={"regime": "BULL", "labelZh": "🟢 牛市順風"},
                backtest_summary={"ok": False},
                data_map={"0700.HK": high_df, "1199.HK": low_df},
                min_avg_turnover_20d=None,
                output_dir=tmpdir,
            )
            self.assertEqual(payload_all["meta"]["hitCount"], 2)
            self.assertIsNone(payload_all["meta"]["minAvgTurnover20d"])
            cand0 = payload_all["candidates"][0]
            self.assertIsNotNone(cand0["avgTurnover20d"])
            self.assertEqual(cand0["liquidityTier"], "HIGH")
            self.assertAlmostEqual(cand0["stopLossPct"], 5.0, places=2)
            self.assertIn("接近月結", cand0["hkOptionGuide"]["settlement_warning"])

            payload_filtered = screener.export_hk_dashboard_snapshot(
                trade_date="2026-12-23",
                scanned_count=225,
                candidates=[c1, c2],
                market_regime={"regime": "BULL", "labelZh": "🟢 牛市順風"},
                backtest_summary={"ok": False},
                data_map={"0700.HK": high_df, "1199.HK": low_df},
                min_avg_turnover_20d=10_000_000.0,
                output_dir=tmpdir,
            )
            self.assertEqual(payload_filtered["meta"]["hitCount"], 1)
            self.assertEqual(payload_filtered["meta"]["minAvgTurnover20d"], 10_000_000.0)
            self.assertEqual(payload_filtered["candidates"][0]["ticker"], "0700.HK")

    def test_build_hk_option_guidance_settlement_window_warnings(self) -> None:
        # Mid-month: no settlement warning
        mid_month = screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 10))
        self.assertTrue(mid_month.in_whitelist)
        self.assertIsNone(mid_month.settlement_warning)

        # Near month-end (Dec 2026 expiry is 2026-12-30, 2 days away)
        near_settle = screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 28))
        self.assertEqual(
            near_settle.settlement_warning,
            "接近月結（剩餘 2 日），留意時間值加速衰減與轉倉",
        )

        # Direct dte <= 5 trigger inside build_hk_option_guidance
        with patch.object(screener, "_suggest_hkex_expiry_month", return_value=("2026年12月合約（即月，約 3 DTE）", 3)):
            low_dte = screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 10))
        self.assertEqual(
            low_dte.settlement_warning,
            "接近月結（剩餘 3 日），留意時間值加速衰減與轉倉",
        )

        # Non-whitelist returns in_whitelist=False and settlement_warning=None
        non_wl = screener.build_hk_option_guidance("1199.HK", 6.93, date(2026, 12, 30))
        self.assertFalse(non_wl.in_whitelist)
        self.assertIsNone(non_wl.settlement_warning)

        # Post-expiry last day of month -> normal
        post_expiry = screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 31))
        self.assertIsNone(post_expiry.settlement_warning)

    def test_reports_include_turnover_and_settlement_warning(self) -> None:
        guide = screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 28))
        cand = screener.StockCandidate(
            ticker="0700.HK",
            display_code="0700",
            name="騰訊控股",
            close=420.0,
            pct_change=3.5,
            vol_ratio=2.2,
            tv_url="https://www.tradingview.com/chart/?symbol=HKEX:700",
            trade_date="2026-12-28",
            stop_loss=400.0,
            hk_option_guide=guide,
            avg_turnover_20d=1_250_000_000.0,
            liquidity_tier="HIGH",
            liquidity_label_zh="高流動性",
        )
        tg = "\n".join(screener.build_telegram_messages("HK", [cand], 225, "2026-12-28"))
        self.assertIn("20日均額 HK$12.50億 高流動性", tg)
        self.assertIn("接近月結（剩餘 2 日），留意時間值加速衰減與轉倉", tg)
        self.assertIn("-4.76%", tg)

        plain = screener.format_plain_report("HK", [cand], 225, "2026-12-28")
        self.assertIn("20日均額：HK$12.50億（高流動性）", plain)
        self.assertIn("結算警示：接近月結（剩餘 2 日），留意時間值加速衰減與轉倉", plain)

    def test_check_hk_bear_breakdown_positive_and_negative_cases(self) -> None:
        # 1. Valid bear breakdown (Close ~ 103, avg vol ~ 415k -> 20d avg turnover ~ HK$43M >= HK$20M)
        valid_df = _make_bear_breakdown_df(start_price=200.0, base_vol=400_000.0, breakdown_vol=700_000.0)
        res = screener.check_hk_bear_breakdown(valid_df)
        self.assertIsNotNone(res)
        self.assertEqual(len(res), 6)
        close_t, pct_change, vol_ratio, trade_date_str, close_pos, avg_to_m = res
        self.assertLess(pct_change, 0.0)
        self.assertGreaterEqual(vol_ratio, 1.3)
        self.assertEqual(trade_date_str, "2026-12-23")
        self.assertLessEqual(close_pos, 0.40)
        self.assertGreaterEqual(avg_to_m, 20.0)

        # 2. Negative: liquidity below HK$20M floor (avg turnover ~ HK$4.3M)
        low_liq_df = _make_bear_breakdown_df(start_price=200.0, base_vol=40_000.0, breakdown_vol=70_000.0)
        self.assertIsNone(screener.check_hk_bear_breakdown(low_liq_df))

        # 3. Negative: long lower wick fake breakdown (close_pos ~ 0.74 > 0.40)
        wick_df = _make_bear_breakdown_df(
            start_price=200.0,
            base_vol=400_000.0,
            breakdown_vol=700_000.0,
            long_lower_wick=True,
        )
        self.assertIsNone(screener.check_hk_bear_breakdown(wick_df))

        # 4. Negative: volume ratio < 1.3x
        low_vol_df = _make_bear_breakdown_df(start_price=200.0, base_vol=400_000.0, breakdown_vol=480_000.0)
        self.assertIsNone(screener.check_hk_bear_breakdown(low_vol_df))

        # 5. Negative: does not break below prior 20-day low
        no_break_df = _make_bear_breakdown_df(
            start_price=200.0,
            base_vol=400_000.0,
            breakdown_vol=700_000.0,
            break_prev_low=False,
        )
        self.assertIsNone(screener.check_hk_bear_breakdown(no_break_df))

        # 6. Negative: uptrending stock fails Close < EMA50 < SMA200
        bull_df = _make_five_dim_df(base_price=100.0, base_vol=400_000.0, breakout_vol=800_000.0)
        self.assertIsNone(screener.check_hk_bear_breakdown(bull_df))

        # 7. Negative: fewer than 201 bars
        short_df = _make_bear_breakdown_df(n=150)
        self.assertIsNone(screener.check_hk_bear_breakdown(short_df))

    def test_hk_bear_shadow_export_and_independent_bear_backtest(self) -> None:
        # Build 260-bar series with clean bear breakdown at bar 220 followed by further decline
        n = 260
        closes = [220.0 - i * 0.40 for i in range(n)]
        opens = [c + 0.15 for c in closes]
        highs = [c + 0.35 for c in closes]
        lows = [c - 0.35 for c in closes]
        vols = [400_000.0] * n

        base_lvl = closes[199]
        for i in range(200, 220):
            closes[i] = base_lvl
            opens[i] = base_lvl + 0.10
            highs[i] = base_lvl + 0.40
            lows[i] = base_lvl - 0.40
            vols[i] = 400_000.0
        opens[220] = base_lvl - 0.10
        highs[220] = base_lvl + 0.10
        closes[220] = base_lvl - 3.60
        lows[220] = base_lvl - 4.00
        vols[220] = 720_000.0
        for i in range(221, n):
            closes[i] = closes[220] - (i - 220) * 0.60
            opens[i] = closes[i] + 0.20
            highs[i] = closes[i] + 0.30
            lows[i] = closes[i] - 0.30

        bear_df = pd.DataFrame(
            {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols},
            index=pd.bdate_range(end="2026-12-23", periods=n),
        )
        bear_bt = screener._compute_hk_bear_backtest({"0981.HK": bear_df})
        self.assertTrue(bear_bt["ok"])
        self.assertEqual(bear_bt["direction"], "SHORT")
        self.assertGreaterEqual(bear_bt["totalSignals"], 1)
        self.assertEqual(bear_bt["horizon10d"]["winRatePct"], 100.0)
        self.assertGreater(bear_bt["horizon10d"]["avgReturnPct"], 0.0)

        bear_cand = screener.HKBearCandidate(
            ticker="0981.HK",
            display_code="0981",
            name="中芯國際",
            close=20.0,
            pct_change=-4.2,
            vol_ratio=1.85,
            close_pos=0.12,
            avg_turnover_20d_m=65.4,
            atr14=1.20,
            stop_loss=round(20.0 + 1.5 * 1.20, 2),
            tv_url="https://www.tradingview.com/chart/?symbol=HKEX:981",
            trade_date="2026-12-23",
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            payload = screener.export_hk_dashboard_snapshot(
                trade_date="2026-12-23",
                scanned_count=225,
                candidates=[],
                market_regime={"regime": "BEAR", "labelZh": "🔴 熊市防守"},
                backtest_summary={"ok": False},
                data_map={"0981.HK": bear_df},
                output_dir=tmpdir,
                bear_candidates=[bear_cand],
                bear_backtest=bear_bt,
            )
            # Long candidates and backtest remain completely untouched
            self.assertEqual(payload["meta"]["hitCount"], 0)
            self.assertEqual(payload["meta"]["bearHitCount"], 1)
            self.assertEqual(payload["candidates"], [])
            self.assertEqual(payload["backtest"], {"ok": False})
            # Shadow bearCandidates and bearBacktest exported cleanly at top level
            self.assertEqual(len(payload["bearCandidates"]), 1)
            b0 = payload["bearCandidates"][0]
            self.assertEqual(b0["ticker"], "0981.HK")
            self.assertEqual(b0["displayCode"], "0981")
            self.assertEqual(b0["avgTurnover20dM"], 65.4)
            self.assertEqual(b0["atr14"], 1.20)
            self.assertEqual(b0["stopLoss"], 21.8)
            self.assertEqual(b0["tvUrl"], "https://www.tradingview.com/chart/?symbol=HKEX:981")
            self.assertTrue(payload["bearBacktest"]["ok"])

    def test_sync_hk_smallcap_extra_json_csv_filters_and_cap(self) -> None:
        from scripts import sync_hk_smallcap_extra as sync_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "hk_extra_universe.json")

            # 1. Missing input safely skips and exits 0
            exit_code = sync_mod.main(["--input", os.path.join(tmpdir, "nonexistent.json"), "--output", out_path])
            self.assertEqual(exit_code, 0)
            self.assertFalse(os.path.exists(out_path))

            # 2. JSON input: normalization, risk keyword & suspension exclusion, defaults preserved
            json_in = os.path.join(tmpdir, "hk_smallcap_data.json")
            with open(json_in, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "candidates": [
                            {"ticker": "992", "name": "聯想重複", "sector": "科技"},
                            {"ticker": "0014", "name": "希慎興業", "sector": "地產", "stockConnect": True},
                            {"code": "HKEX:23", "name": "東亞銀行", "sector": "銀行", "stockConnect": True},
                            {"ticker": "1001.HK", "name": "風險A", "notes": "近期宣布供股折讓集資"},
                            {"ticker": "1002.HK", "name": "風險B", "warnings": ["十合一合股"]},
                            {"ticker": "1003.HK", "name": "風險C", "riskFlags": ["嚴重攤薄"]},
                            {"ticker": "1004.HK", "name": "風險D", "status": "清盤呈請"},
                            {"ticker": "1005.HK", "name": "風險E", "status": "面臨除牌"},
                            {"ticker": "1006.HK", "name": "停牌股", "isSuspended": True},
                            {"ticker": "12345.HK", "name": "窩輪非正股"},
                        ]
                    },
                    f,
                    ensure_ascii=False,
                )

            res = sync_mod.sync_hk_smallcap_extra(input_path=json_in, output_path=out_path, max_items=50)
            self.assertFalse(res["skipped"])
            self.assertEqual(res["addedCount"], 2)
            self.assertEqual(res["excludedCount"], 6)
            self.assertEqual(res["totalCount"], 5)

            with open(out_path, encoding="utf-8") as f:
                data = json.load(f)
            stocks = data["stocks"]
            # Defaults always preserved
            self.assertIn("0992.HK", stocks)
            self.assertIn("1024.HK", stocks)
            self.assertIn("6618.HK", stocks)
            # Clean normalized 4-digit stocks added
            self.assertEqual(stocks["0014.HK"]["name"], "希慎興業")
            self.assertEqual(stocks["0023.HK"]["name"], "東亞銀行")
            # Risky / suspended / 5-digit excluded
            for bad in ("1001.HK", "1002.HK", "1003.HK", "1004.HK", "1005.HK", "1006.HK", "12345.HK"):
                self.assertNotIn(bad, stocks)

            # 3. CSV input + max-items cap enforcement
            csv_in = os.path.join(tmpdir, "hk_smallcap_data.csv")
            with open(csv_in, "w", encoding="utf-8", newline="") as f:
                f.write("ticker,name,sector,stockConnect,status\n")
                for idx in range(200, 215):
                    f.write(f"{idx},測試股{idx},工業,true,normal\n")
                f.write("299,停牌測試,工業,false,停牌\n")

            out_cap = os.path.join(tmpdir, "hk_extra_capped.json")
            res_csv = sync_mod.sync_hk_smallcap_extra(input_path=csv_in, output_path=out_cap, max_items=6)
            self.assertEqual(res_csv["totalCount"], 6)
            self.assertEqual(res_csv["excludedCount"], 1)
            with open(out_cap, encoding="utf-8") as f:
                capped_stocks = json.load(f)["stocks"]
            self.assertEqual(len(capped_stocks), 6)
            self.assertIn("0992.HK", capped_stocks)
            self.assertIn("1024.HK", capped_stocks)
            self.assertIn("6618.HK", capped_stocks)
            self.assertIn("0200.HK", capped_stocks)
            self.assertNotIn("0299.HK", capped_stocks)

    def test_hk_top30_whitelist_integrity_and_ticker_normalization(self) -> None:
        from scripts import sync_hk_smallcap_extra as sync_mod

        # Whitelist has exactly 30 valid 4-digit XXXX.HK entries, all present in HK_MAJOR_STOCKS
        self.assertEqual(len(screener.HK_TOP30_OPTIONS_WHITELIST), 30)
        for sym in screener.HK_TOP30_OPTIONS_WHITELIST:
            self.assertRegex(sym, r"^\d{4}\.HK$")
            self.assertIn(sym, screener.HK_MAJOR_STOCKS)
            self.assertEqual(screener._normalize_hk_ticker(sym), sym)
            self.assertEqual(sync_mod.normalize_hk_ticker_4digit(sym), sym)

        # Secondary-pool default preserved stocks match screener normalization & universe
        for sym in sync_mod.DEFAULT_PRESERVED_STOCKS:
            self.assertEqual(screener._normalize_hk_ticker(sym), sym)
            self.assertEqual(sync_mod.normalize_hk_ticker_4digit(sym), sym)
            self.assertIn(sym, screener.HK_MAJOR_STOCKS)
        self.assertIn("1024.HK", screener.HK_TOP30_OPTIONS_WHITELIST)

        # Normalization consistency across variants and edge cases
        variants = [
            ("700", "0700.HK"),
            (700, "0700.HK"),
            (700.0, "0700.HK"),
            ("0700", "0700.HK"),
            ("0000700.hk", "0700.HK"),
            ("HKEX:700", "0700.HK"),
            ("HKEX: 0005", "0005.HK"),
            ("SEHK:0941", "0941.HK"),
            ("HKG:9988.HKG", "9988.HK"),
        ]
        for raw, expected in variants:
            self.assertEqual(screener._normalize_hk_ticker(raw), expected)
            self.assertEqual(sync_mod.normalize_hk_ticker_4digit(raw), expected)

        invalid_inputs = [None, "", "   ", "0", "0000.HK", 0, -700, 700.5, True, False, float("nan"), float("inf"), "AAPL", "0700.US"]
        for raw in invalid_inputs:
            self.assertIsNone(screener._normalize_hk_ticker(raw))
            self.assertIsNone(sync_mod.normalize_hk_ticker_4digit(raw))

        # 5-digit codes (warrants/CBBCs): screener preserves, secondary-pool 4-digit normalizer rejects
        self.assertEqual(screener._normalize_hk_ticker("12345.HK"), "12345.HK")
        self.assertIsNone(sync_mod.normalize_hk_ticker_4digit("12345.HK"))

        # Unnormalized whitelist tickers still match in build_hk_option_guidance
        for raw_wl in ("700", "0700", "00700.hk", "HKEX:700", "SEHK:0005", " 2800.HK "):
            g = screener.build_hk_option_guidance(raw_wl, 100.0, date(2026, 12, 10))
            self.assertTrue(g.in_whitelist, f"Expected {raw_wl!r} to match whitelist")
            self.assertIsNotNone(g.strike_low)
            self.assertIsNotNone(g.expiry_label)

        # TradingView URL handles unnormalized HK tickers without ValueError
        self.assertEqual(
            screener.build_tradingview_url("0700.hk", "HK"),
            "https://www.tradingview.com/chart/?symbol=HKEX:700",
        )
        self.assertEqual(
            screener.build_tradingview_url("HKEX:0005", "HK"),
            "https://www.tradingview.com/chart/?symbol=HKEX:5",
        )

    def test_hk_monthly_expiry_dte_and_warning_boundaries(self) -> None:
        # Weekend, month-end, and leap-year penultimate-business-day checks
        self.assertEqual(screener._hkex_monthly_expiry_date(2026, 12), date(2026, 12, 30))  # Thu 31 -> Wed 30
        self.assertEqual(screener._hkex_monthly_expiry_date(2026, 1), date(2026, 1, 29))    # Sat 31 -> Thu 29
        self.assertEqual(screener._hkex_monthly_expiry_date(2024, 2), date(2024, 2, 28))    # Leap Thu 29 -> Wed 28
        self.assertEqual(screener._hkex_monthly_expiry_date(2026, 2), date(2026, 2, 26))    # Non-leap Sat 28 -> Thu 26
        self.assertEqual(screener._hkex_monthly_expiry_date(2026, 5), date(2026, 5, 28))    # Sun 31 -> Thu 28
        self.assertEqual(screener._hkex_monthly_expiry_date(2026, 8), date(2026, 8, 28))    # Mon 31 -> Fri 28 (skips weekend)

        # Full leap-year scan: always returns valid expiry label & DTE >= 14
        cur = date(2024, 1, 1)
        while cur <= date(2024, 12, 31):
            lbl, dte = screener._suggest_hkex_expiry_month(cur)
            self.assertIn("合約", lbl)
            self.assertGreaterEqual(dte, 14)
            cur += timedelta(days=1)

        # Year rollover Dec -> Jan
        lbl_roll, dte_roll = screener._suggest_hkex_expiry_month(date(2026, 12, 28))
        self.assertTrue(lbl_roll.startswith("2027年1月合約"))
        self.assertEqual(dte_roll, (date(2027, 1, 28) - date(2026, 12, 28)).days)

        # ref_date coercion: datetime, ISO string, and None never raise TypeError
        g_dt = screener.build_hk_option_guidance("0700.HK", 420.0, datetime(2026, 12, 28, 16, 10))
        self.assertEqual(g_dt.settlement_warning, "接近月結（剩餘 2 日），留意時間值加速衰減與轉倉")
        g_str = screener.build_hk_option_guidance("0700.HK", 420.0, "2026-12-28")
        self.assertEqual(g_str.settlement_warning, "接近月結（剩餘 2 日），留意時間值加速衰減與轉倉")
        g_none = screener.build_hk_option_guidance("0700.HK", 420.0, None)
        self.assertTrue(g_none.in_whitelist)
        self.assertIsNotNone(g_none.expiry_label)

        # NaT-like datetime subclass must NOT raise ValueError
        class _FakeNaT(datetime):
            def __eq__(self, other):
                return False

            def __ne__(self, other):
                return True

            def date(self):
                raise ValueError("NaTType does not support date")

        g_nat = screener.build_hk_option_guidance("0700.HK", 420.0, _FakeNaT(2026, 1, 1))
        self.assertTrue(g_nat.in_whitelist)
        self.assertIsNotNone(g_nat.expiry_label)

        # Non-midnight tz-aware UTC datetime converts to HKT (2026-12-30T17:00:00Z == 2026-12-31 01:00 HKT -> post-expiry)
        utc_post_hkt = datetime(2026, 12, 30, 17, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(screener._coerce_hk_ref_date(utc_post_hkt), date(2026, 12, 31))
        g_utc_post = screener.build_hk_option_guidance("0700.HK", 420.0, utc_post_hkt)
        self.assertIsNone(g_utc_post.settlement_warning)

        # Non-midnight UTC ISO string also converts to HKT
        self.assertEqual(screener._coerce_hk_ref_date("2026-12-30T17:00:00Z"), date(2026, 12, 31))
        # Pure midnight UTC calendar date is preserved without shifting
        self.assertEqual(screener._coerce_hk_ref_date(datetime(2026, 12, 30, 0, 0, 0, tzinfo=timezone.utc)), date(2026, 12, 30))

        # Exact HK_SETTLEMENT_WARN_DAYS (=5) boundary tests around 2026-12-30 expiry
        self.assertIsNone(screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 24)).settlement_warning)  # 6d
        self.assertEqual(
            screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 25)).settlement_warning,
            "接近月結（剩餘 5 日），留意時間值加速衰減與轉倉",
        )
        self.assertEqual(
            screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 30)).settlement_warning,
            "接近月結（剩餘 0 日），留意時間值加速衰減與轉倉",
        )
        self.assertIsNone(screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 31)).settlement_warning)  # -1d

        # Mocked negative / NaN / zero DTE handling
        with patch.object(screener, "_suggest_hkex_expiry_month", return_value=("2026年12月合約（即月，約 -2 DTE）", -2)):
            g_neg = screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 10))
        self.assertIsNone(g_neg.settlement_warning)
        self.assertIsNone(g_neg.dte)

        with patch.object(screener, "_suggest_hkex_expiry_month", return_value=("2026年12月合約（即月，約 0 DTE）", 0)):
            g_zero = screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 10))
        self.assertEqual(g_zero.settlement_warning, "接近月結（剩餘 0 日），留意時間值加速衰減與轉倉")
        self.assertEqual(g_zero.dte, 0)

        with patch.object(screener, "_suggest_hkex_expiry_month", return_value=("2026年12月合約", float("nan"))):
            g_nan_dte = screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 10))
        self.assertIsNone(g_nan_dte.dte)
        self.assertIsNone(g_nan_dte.settlement_warning)

        # IEEE-754 floating-point strike boundary (0.30 / 0.10 == 2.9999999999999996) must stay strictly OTM
        g_fp = screener.build_hk_option_guidance("0700.HK", 0.30, date(2026, 12, 10))
        self.assertGreater(g_fp.strike_low, 0.30)
        self.assertEqual(g_fp.strike_low, 0.40)

        # Invalid close prices (0, negative, NaN, inf, None) never crash and omit strikes
        for bad_px in (0.0, -10.0, float("nan"), float("inf"), None):
            g_bad = screener.build_hk_option_guidance("0700.HK", bad_px, date(2026, 12, 10))
            self.assertTrue(g_bad.in_whitelist)
            self.assertIsNone(g_bad.strike_low)
            self.assertIsNone(g_bad.strike_high)
            self.assertIsNotNone(g_bad.expiry_label)

    def test_stop_loss_pct_boundaries_and_snapshot_report_safety(self) -> None:
        # Direct helper boundary matrix (LONG)
        self.assertAlmostEqual(screener._compute_hk_stop_loss_pct(100.0, 95.0), 5.0, places=2)
        self.assertAlmostEqual(screener._compute_hk_stop_loss_pct(10.0, 5.0), 50.0, places=2)
        self.assertIsNone(screener._compute_hk_stop_loss_pct(100.0, None))
        self.assertIsNone(screener._compute_hk_stop_loss_pct(None, 95.0))
        self.assertIsNone(screener._compute_hk_stop_loss_pct(100.0, float("nan")))
        self.assertIsNone(screener._compute_hk_stop_loss_pct(float("nan"), 95.0))
        self.assertIsNone(screener._compute_hk_stop_loss_pct(100.0, float("inf")))
        self.assertIsNone(screener._compute_hk_stop_loss_pct(float("-inf"), 95.0))
        self.assertIsNone(screener._compute_hk_stop_loss_pct(100.0, 0.0))       # zero stop
        self.assertIsNone(screener._compute_hk_stop_loss_pct(0.0, 95.0))        # zero close
        self.assertIsNone(screener._compute_hk_stop_loss_pct(100.0, 100.0))     # 0% distance
        self.assertIsNone(screener._compute_hk_stop_loss_pct(100.0, 99.999))    # rounds to 0.0%
        self.assertIsNone(screener._compute_hk_stop_loss_pct(100.0, -5.0))      # negative stop
        self.assertIsNone(screener._compute_hk_stop_loss_pct(-100.0, -105.0))   # negative close
        self.assertIsNone(screener._compute_hk_stop_loss_pct(100.0, 105.0))     # inverted long stop
        self.assertIsNone(screener._compute_hk_stop_loss_pct(100.0, 49.0))      # extreme 51% > 50%
        self.assertIsNone(screener._compute_hk_stop_loss_pct(100.0, 0.01))      # extreme 99.99%
        self.assertIsNone(screener._compute_hk_stop_loss_pct(True, 0.5))        # bool guard

        # SHORT direction boundary matrix
        self.assertAlmostEqual(screener._compute_hk_stop_loss_pct(20.0, 21.8, direction="SHORT"), 9.0, places=2)
        self.assertIsNone(screener._compute_hk_stop_loss_pct(20.0, 19.0, direction="SHORT"))  # inverted short
        self.assertIsNone(screener._compute_hk_stop_loss_pct(20.0, 20.0, direction="SHORT"))  # 0%
        self.assertIsNone(screener._compute_hk_stop_loss_pct(20.0, 35.0, direction="SHORT"))  # extreme 75%

        # Snapshot export + Telegram + Plain report safety for all invalid stop_loss inputs
        bad_stops = [
            ("0700.HK", "0700", None),
            ("9988.HK", "9988", float("nan")),
            ("3690.HK", "3690", 0.0),
            ("1810.HK", "1810", -5.0),
            ("1211.HK", "1211", 105.0),  # inverted (> close 100)
            ("0388.HK", "0388", 0.01),   # extreme (99.99%)
            ("0941.HK", "0941", 100.0),  # equal to close (0%)
        ]
        cands = [
            screener.StockCandidate(
                ticker=t,
                display_code=dc,
                name=f"測試{dc}",
                close=100.0,
                pct_change=3.0,
                vol_ratio=2.0,
                tv_url=screener.build_tradingview_url(t, "HK"),
                trade_date="2026-12-23",
                stop_loss=sl,
                hk_option_guide=screener.build_hk_option_guidance(t, 100.0, date(2026, 12, 10)),
            )
            for t, dc, sl in bad_stops
        ]

        def _reject_nonstandard_json_constant(token: str):
            raise AssertionError(f"Non-standard JSON token emitted: {token}")

        with tempfile.TemporaryDirectory() as tmpdir:
            payload = screener.export_hk_dashboard_snapshot(
                trade_date="2026-12-23",
                scanned_count=225,
                candidates=cands,
                market_regime={"regime": "BULL", "labelZh": "🟢 牛市順風"},
                backtest_summary={"ok": False},
                data_map={},
                output_dir=tmpdir,
            )
            with open(os.path.join(tmpdir, "hk_breakouts_data.json"), encoding="utf-8") as f:
                raw_json = f.read()
            parsed = json.loads(raw_json, parse_constant=_reject_nonstandard_json_constant)
            self.assertEqual(len(parsed["candidates"]), len(bad_stops))
            for item in payload["candidates"]:
                self.assertIsNone(item["stopLoss"])
                self.assertIsNone(item["stopLossPct"])

        tg = "\n".join(screener.build_telegram_messages("HK", cands, 225, "2026-12-23"))
        plain = screener.format_plain_report("HK", cands, 225, "2026-12-23")
        for out in (tg, plain):
            self.assertNotIn("nan", out.lower())
            self.assertNotIn("--", out)
            self.assertNotIn("-100.00%", out)
            self.assertNotIn("止損參考", out)
            self.assertNotIn("ATR止損", out)

        # Non-finite vol_ratio, rs_63d_pct, ema50_ext_pct in snapshot signalHistory & Telegram/plain reports
        nan_metrics_cand = screener.StockCandidate(
            ticker="0700.HK",
            display_code="0700",
            name="騰訊控股",
            close=420.0,
            pct_change=2.5,
            vol_ratio=float("nan"),
            tv_url=screener.build_tradingview_url("0700.HK", "HK"),
            trade_date="2026-12-23",
            stop_loss=400.0,
            rs_63d_pct=float("inf"),
            ema50_ext_pct=float("nan"),
            is_overextended=True,
            hk_option_guide=screener.build_hk_option_guidance("0700.HK", 420.0, date(2026, 12, 10)),
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            payload_nan = screener.export_hk_dashboard_snapshot(
                trade_date="2026-12-23",
                scanned_count=225,
                candidates=[nan_metrics_cand],
                market_regime={"regime": "BULL", "labelZh": "🟢 牛市順風"},
                backtest_summary={"ok": False},
                data_map={},
                output_dir=tmpdir,
            )
            hist_entries = [h for h in payload_nan["signalHistory"] if h.get("ticker") == "0700.HK"]
            self.assertTrue(hist_entries)
            self.assertNotIn("nan", hist_entries[0]["detail"].lower())
            self.assertNotIn("inf", hist_entries[0]["detail"].lower())
        tg_nan = "\n".join(screener.build_telegram_messages("HK", [nan_metrics_cand], 225, "2026-12-23"))
        plain_nan = screener.format_plain_report("HK", [nan_metrics_cand], 225, "2026-12-23")
        for out in (tg_nan, plain_nan):
            self.assertNotIn("nan", out.lower())
            self.assertNotIn("inf", out.lower())
            self.assertNotIn("追高警戒", out)

    def test_secondary_pool_schema_handoff_and_sync_edge_cases(self) -> None:
        from scripts import sync_hk_smallcap_extra as sync_mod

        # sanitize_stop_loss_pct boundary checks
        self.assertEqual(sync_mod.sanitize_stop_loss_pct(6.5), 6.5)
        self.assertEqual(sync_mod.sanitize_stop_loss_pct("7.25%"), 7.25)
        self.assertEqual(sync_mod.sanitize_stop_loss_pct(50.0), 50.0)
        self.assertEqual(sync_mod.sanitize_stop_loss_pct(None, close=100.0, stop_loss=92.0), 8.0)
        for bad in (None, "", "NaN", float("nan"), float("inf"), float("-inf"), 0, 0.0, -4.5, 50.01, 100.0, 150.0, True):
            self.assertIsNone(sync_mod.sanitize_stop_loss_pct(bad))
        self.assertIsNone(sync_mod.sanitize_stop_loss_pct(None, close=100.0, stop_loss=105.0))  # inverted
        self.assertIsNone(sync_mod.sanitize_stop_loss_pct(None, close=100.0, stop_loss=100.0))  # 0%
        self.assertIsNone(sync_mod.sanitize_stop_loss_pct(None, close=100.0, stop_loss=0.0))    # zero
        self.assertIsNone(sync_mod.sanitize_stop_loss_pct(None, close=100.0, stop_loss=40.0))   # 60% extreme

        # NaN flags must NOT falsely suspend or set stockConnect=True
        self.assertFalse(sync_mod._is_truthy_flag(float("nan")))
        self.assertIsNone(sync_mod._parse_optional_bool(float("nan")))
        self.assertIsNone(sync_mod._parse_optional_bool(float("inf")))

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "hk_extra_universe.json")
            # Step 1: initial sync with valid stock, NaN metadata/flags, and mixed stopLossPct values
            in1 = os.path.join(tmpdir, "radar1.json")
            with open(in1, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "candidates": [
                            {"ticker": "14", "name": "希慎興業", "sector": "地產", "stockConnect": True, "stopLossPct": 6.25},
                            {"ticker": "23", "name": "東亞銀行", "sector": "銀行", "stopLossPct": -5.0},
                            {"ticker": "0041.HK", "name": "NaN", "sector": "null", "stopLossPct": 120.0},
                            {"ticker": "0100.HK", "name": "倒掛測試", "close": 10.0, "stopLoss": 11.0},
                        ]
                    },
                    f,
                    ensure_ascii=False,
                )
            res1 = sync_mod.sync_hk_smallcap_extra(input_path=in1, output_path=out_path, max_items=50)
            self.assertEqual(res1["addedCount"], 4)
            with open(out_path, encoding="utf-8") as f:
                data1 = json.load(f)
            self.assertEqual(data1["stocks"]["0014.HK"]["stopLossPct"], 6.25)
            self.assertNotIn("stopLossPct", data1["stocks"]["0023.HK"])
            self.assertEqual(data1["stocks"]["0041.HK"]["name"], "0041.HK")
            self.assertEqual(data1["stocks"]["0041.HK"]["sector"], "細價股雷達")
            self.assertNotIn("stopLossPct", data1["stocks"]["0041.HK"])
            self.assertNotIn("stopLossPct", data1["stocks"]["0100.HK"])

            # Step 2: subsequent sync flags previously saved 0023.HK as suspended -> must evict it
            in2 = os.path.join(tmpdir, "radar2.json")
            with open(in2, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "candidates": [
                            {"ticker": "0023.HK", "name": "東亞銀行", "isSuspended": True},
                        ]
                    },
                    f,
                    ensure_ascii=False,
                )
            res2 = sync_mod.sync_hk_smallcap_extra(input_path=in2, output_path=out_path, max_items=50)
            self.assertEqual(res2["excludedCount"], 1)
            with open(out_path, encoding="utf-8") as f:
                data2 = json.load(f)
            self.assertNotIn("0023.HK", data2["stocks"])
            self.assertIn("0014.HK", data2["stocks"])

            # Step 3: Handoff to screener.get_hk_universe & build_hk_option_guidance
            with patch.object(screener, "_http_get_with_retry", return_value=None):
                uni = screener.get_hk_universe(extra_universe_path=out_path)
            self.assertEqual(uni["0014.HK"], ("希慎興業", "HKEX"))
            self.assertNotIn("0023.HK", uni)
            self.assertTrue(screener.build_hk_option_guidance("1024.HK", 55.0, date(2026, 12, 10)).in_whitelist)
            self.assertFalse(screener.build_hk_option_guidance("0014.HK", 14.0, date(2026, 12, 10)).in_whitelist)

            # Step 4: Screener loader also rejects manually-injected risky / NaN entries in secondary pool JSON
            dirty_extra = os.path.join(tmpdir, "dirty_extra.json")
            with open(dirty_extra, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "_comment": "dirty test",
                        "stocks": {
                            "0050.HK": {"name": "正常股", "isSuspended": False},
                            "0051.HK": {"name": "停牌風險", "isSuspended": True},
                            "0052.HK": {"name": "宣布供股公司"},
                            "0053.HK": {"name": "NaN"},
                        },
                    },
                    f,
                    ensure_ascii=False,
                )
            loaded = screener._load_local_hk_extra_universe(dirty_extra)
            self.assertEqual(loaded.get("0050.HK"), "正常股")
            self.assertNotIn("0051.HK", loaded)
            self.assertNotIn("0052.HK", loaded)
            self.assertEqual(loaded.get("0053.HK"), "")

    def test_sync_hk_smallcap_latest_json_corrupt_guard_and_min_turnover(self) -> None:
        from scripts import sync_hk_smallcap_extra as sync_mod

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "hk_extra_universe.json")
            latest_in = os.path.join(tmpdir, "latest.json")
            with open(latest_in, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "updated_at": "2026-12-28 21:14 HKT",
                        "scan_date": "2026-12-28",
                        "stocks": [
                            {
                                "ticker": "02535",
                                "name": "泓基集团",
                                "turnover_m": 4.5,
                                "top5_pct": 74.11,
                                "top10_pct": 85.74,
                                "top5_delta_5d": 1.85,
                                "corp_action_status": "NORMAL",
                                "corp_action_summary": "正常（近24個月無合股/供股紀錄）",
                                "sdi_status": "NONE",
                                "sdi_summary": "近30日無異動",
                                "priority_score": 40,
                            },
                            {
                                "ticker": "SEHK:01888",
                                "name": "乾涸測試",
                                "turnover_m": 3.2,
                                "top5_pct": 78.5,
                                "corp_action_status": "DRIED_UP_LAUNCH",
                                "corp_action_summary": "⭐ 供乾起飛（供股完成於 2026/11/10，距今 48 日＋籌碼歸邊）",
                                "sdi_status": "INSIDER_BUYING",
                                "sdi_summary": "董事近30日增持 2 次",
                                "tags": ["⭐ 供乾起飛", "💰 內部增持"],
                            },
                            {
                                "ticker": "HKG:08451.HKG",
                                "name": "低流動性假量股",
                                "turnover_m": 0.45,
                                "corp_action_status": "NORMAL",
                            },
                            {
                                "ticker": "08452",
                                "name": "缺成交額不誤殺",
                                "corp_action_status": "NORMAL",
                            },
                            {
                                "ticker": "08453",
                                "name": "老千股測試",
                                "turnover_m": 6.0,
                                "corp_action_status": "EXCLUDE_SERIAL_DILUTER",
                            },
                        ],
                    },
                    f,
                    ensure_ascii=False,
                )

            res = sync_mod.sync_hk_smallcap_extra(input_path=latest_in, output_path=out_path, max_items=50, min_turnover_m=2.0)
            self.assertFalse(res["skipped"])
            self.assertEqual(res["sourceScanDate"], "2026-12-28")
            self.assertEqual(res["addedCount"], 3)
            self.assertEqual(res["excludedCount"], 1)
            self.assertEqual(res["filteredLowTurnoverCount"], 1)

            with open(out_path, encoding="utf-8") as f:
                saved_before_corrupt = f.read()
            parsed = json.loads(saved_before_corrupt)
            self.assertEqual(parsed["_syncMeta"]["sourceScanDate"], "2026-12-28")
            stocks = parsed["stocks"]
            self.assertIn("2535.HK", stocks)
            self.assertEqual(stocks["2535.HK"]["ccassTop5Pct"], 74.11)
            self.assertEqual(stocks["2535.HK"]["corpActionStatus"], "NORMAL")
            self.assertEqual(stocks["2535.HK"]["sdiStatus"], "NONE")
            self.assertIn("1888.HK", stocks)
            self.assertEqual(stocks["1888.HK"]["corpActionStatus"], "DRIED_UP_LAUNCH")
            self.assertEqual(stocks["1888.HK"]["sdiStatus"], "INSIDER_BUYING")
            self.assertIn("8452.HK", stocks)       # missing turnover NOT falsely excluded
            self.assertNotIn("8451.HK", stocks)    # below 2.0M turnover filtered
            self.assertNotIn("8453.HK", stocks)    # EXCLUDE_SERIAL_DILUTER excluded

            # Corrupt JSON input must NOT overwrite existing valid hk_extra_universe.json
            corrupt_in = os.path.join(tmpdir, "corrupt_latest.json")
            with open(corrupt_in, "w", encoding="utf-8") as f:
                f.write("{broken json...")
            res_corrupt = sync_mod.sync_hk_smallcap_extra(input_path=corrupt_in, output_path=out_path, max_items=50)
            self.assertTrue(res_corrupt["skipped"])
            self.assertEqual(res_corrupt["reason"], "corrupt_input")
            with open(out_path, encoding="utf-8") as f:
                self.assertEqual(f.read(), saved_before_corrupt)

            # Empty input file must also preserve existing file
            empty_in = os.path.join(tmpdir, "empty.json")
            with open(empty_in, "w", encoding="utf-8") as f:
                f.write("")
            res_empty = sync_mod.sync_hk_smallcap_extra(input_path=empty_in, output_path=out_path, max_items=50)
            self.assertTrue(res_empty["skipped"])
            with open(out_path, encoding="utf-8") as f:
                self.assertEqual(f.read(), saved_before_corrupt)

    def test_hk_extra_universe_staleness_detection_and_snapshot_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            extra_path = os.path.join(tmpdir, "hk_extra_universe.json")
            with open(extra_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "_syncMeta": {"sourceFile": "latest.json", "sourceScanDate": "2026-12-28"},
                        "stocks": {"0992.HK": {"name": "聯想集團"}},
                    },
                    f,
                    ensure_ascii=False,
                )

            # Exactly 3 trading days lag (Dec 29, 30, 31) -> NOT stale
            fresh = screener.evaluate_hk_extra_universe_freshness(
                extra_universe_path=extra_path,
                latest_trade_date="2026-12-31",
                max_stale_trading_days=3,
            )
            self.assertTrue(fresh["available"])
            self.assertFalse(fresh["isStale"])
            self.assertEqual(fresh["tradingDaysLag"], 3)
            self.assertEqual(fresh["status"], "OK")

            # 4 trading days lag (Dec 29, 30, 31, Jan 4; Jan 1 holiday skipped) -> STALE
            stale_ny = screener.evaluate_hk_extra_universe_freshness(
                extra_universe_path=extra_path,
                latest_trade_date="2027-01-04",
                max_stale_trading_days=3,
            )
            self.assertTrue(stale_ny["isStale"])
            self.assertEqual(stale_ny["tradingDaysLag"], 4)
            self.assertEqual(stale_ny["status"], "STALE")
            self.assertIn("滯後 4 個交易日", stale_ny["warningZh"])

            # Dec 24 -> Dec 31 (Dec 25/26 holidays, trading days: Dec 28, 29, 30, 31 = 4) -> STALE
            old_extra = os.path.join(tmpdir, "hk_extra_old.json")
            with open(old_extra, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "_syncMeta": {"sourceScanDate": "2026-12-24"},
                        "stocks": {"0992.HK": {"name": "聯想集團"}},
                    },
                    f,
                    ensure_ascii=False,
                )
            stale_old = screener.evaluate_hk_extra_universe_freshness(
                extra_universe_path=old_extra,
                latest_trade_date="2026-12-31",
                max_stale_trading_days=3,
            )
            self.assertTrue(stale_old["isStale"])
            self.assertEqual(stale_old["tradingDaysLag"], 4)

            # Missing extra file -> non-blocking stale status
            missing = screener.evaluate_hk_extra_universe_freshness(
                extra_universe_path=os.path.join(tmpdir, "missing.json"),
                latest_trade_date="2026-12-31",
            )
            self.assertFalse(missing["available"])
            self.assertTrue(missing["isStale"])
            self.assertEqual(missing["status"], "MISSING")

            # Snapshot export embeds extraUniverseStatus without blocking candidates
            cand = screener.StockCandidate(
                ticker="0700.HK",
                display_code="0700",
                name="騰訊控股",
                close=420.0,
                pct_change=3.1,
                vol_ratio=2.0,
                tv_url=screener.build_tradingview_url("0700.HK", "HK"),
                trade_date="2026-12-31",
                stop_loss=400.0,
            )
            snap = screener.export_hk_dashboard_snapshot(
                trade_date="2026-12-31",
                scanned_count=225,
                candidates=[cand],
                market_regime={"regime": "BULL", "labelZh": "🟢 牛市順風"},
                backtest_summary={"ok": False},
                data_map={},
                output_dir=tmpdir,
                extra_universe_path=old_extra,
            )
            self.assertTrue(snap["meta"]["extraUniverseStale"])
            self.assertEqual(snap["meta"]["extraUniverseDate"], "2026-12-24")
            self.assertTrue(snap["extraUniverseStatus"]["isStale"])
            self.assertEqual(len(snap["candidates"]), 1)

    def test_ccass_corp_action_sdi_weighting_and_missing_value_fallback(self) -> None:
        base = screener.compute_hk_five_dim_base_score(vol_ratio=2.0, close_pos=0.90, rs_63d_pct=10.0)
        self.assertGreaterEqual(base, 60)
        self.assertLessEqual(base, 100)

        # 1. Missing / None / NaN / malformed metadata falls back to None with 0 delta (never fabricates)
        for empty_meta in (
            None,
            {},
            {
                "ccassTop5Pct": float("nan"),
                "ccassTop10Pct": "null",
                "ccassTop5Delta5d": float("inf"),
                "corpActionStatus": "",
                "sdiStatus": None,
            },
        ):
            ev_none = screener.evaluate_hk_chip_and_corp_signals(empty_meta, base_score=base)
            self.assertIsNone(ev_none["ccassTop5Pct"])
            self.assertIsNone(ev_none["ccassTop10Pct"])
            self.assertIsNone(ev_none["ccassTop5Delta5d"])
            self.assertIsNone(ev_none["corpActionStatus"])
            self.assertIsNone(ev_none["sdiStatus"])
            self.assertEqual(ev_none["chipCorpScoreDelta"], 0)
            self.assertEqual(ev_none["compositeScore"], base)
            self.assertEqual(ev_none["chipCorpTags"], [])

        # 2. Bullish chip lock + dried-up launch + SDI insider buying -> positive delta & tags
        ev_bull = screener.evaluate_hk_chip_and_corp_signals(
            {
                "ccassTop5Pct": 76.2,
                "ccassTop10Pct": 88.4,
                "ccassTop5Delta5d": 2.35,
                "corpActionStatus": "DRIED_UP_LAUNCH",
                "corpActionSummary": "⭐ 供乾起飛（距今 45 日）",
                "sdiStatus": "INSIDER_BUYING",
                "sdiSummary": "董事近30日增持 3 次",
            },
            base_score=70,
        )
        self.assertEqual(ev_bull["chipCorpScoreDelta"], 25)
        self.assertEqual(ev_bull["compositeScore"], 95)
        labels_bull = [t["label"] for t in ev_bull["chipCorpTags"]]
        self.assertTrue(any("籌碼鎖定／乾涸期" in lbl for lbl in labels_bull))
        self.assertTrue(any("SDI 內部人增持" in lbl for lbl in labels_bull))

        # 3. Dilution risk + SDI selling -> negative penalty & danger tags
        ev_risk = screener.evaluate_hk_chip_and_corp_signals(
            {
                "ccassTop5Pct": 35.0,
                "ccassTop5Delta5d": -3.1,
                "corpActionStatus": "FREQUENT_DILUTION",
                "sdiStatus": "INSIDER_SELLING",
            },
            base_score=70,
        )
        self.assertEqual(ev_risk["chipCorpScoreDelta"], -27)
        self.assertEqual(ev_risk["compositeScore"], 43)
        labels_risk = [t["label"] for t in ev_risk["chipCorpTags"]]
        self.assertTrue(any("財技攤薄風險" in lbl for lbl in labels_risk))
        self.assertTrue(any("SDI 內部人減持" in lbl for lbl in labels_risk))

    def test_hk_smallcap_liquidity_filter_and_missing_data_protection(self) -> None:
        # Illiquid smallcap (< HK$2M) rejected
        ok_low_avg, reason_low_avg = screener.passes_hk_smallcap_liquidity_filter(
            avg_turnover_20d=650_000.0,
            turnover_today=3_500_000.0,
            is_smallcap=True,
            min_turnover_hkd=2_000_000.0,
        )
        self.assertFalse(ok_low_avg)
        self.assertEqual(reason_low_avg, "below_smallcap_min_turnover_20d")

        # Today's breakout bar below floor rejected (tail-end / auction fake volume guard)
        ok_low_today, reason_low_today = screener.passes_hk_smallcap_liquidity_filter(
            avg_turnover_20d=3_500_000.0,
            turnover_today=800_000.0,
            is_smallcap=True,
            min_turnover_hkd=2_000_000.0,
        )
        self.assertFalse(ok_low_today)
        self.assertEqual(reason_low_today, "below_smallcap_min_turnover_today")

        # Sufficient liquidity passes
        ok_good, _ = screener.passes_hk_smallcap_liquidity_filter(
            avg_turnover_20d=4_200_000.0,
            turnover_today=5_100_000.0,
            is_smallcap=True,
            min_turnover_hkd=2_000_000.0,
        )
        self.assertTrue(ok_good)

        # Missing turnover data must NOT falsely kill
        ok_missing, reason_missing = screener.passes_hk_smallcap_liquidity_filter(
            avg_turnover_20d=None,
            turnover_today=None,
            is_smallcap=True,
            min_turnover_hkd=2_000_000.0,
        )
        self.assertTrue(ok_missing)
        self.assertEqual(reason_missing, "missing_turnover_data_allowed")

        # Non-smallcap blue chip is unaffected by smallcap filter
        ok_major, _ = screener.passes_hk_smallcap_liquidity_filter(
            avg_turnover_20d=500_000.0,
            turnover_today=500_000.0,
            is_smallcap=False,
            min_turnover_hkd=2_000_000.0,
        )
        self.assertTrue(ok_major)

        # Snapshot export applies smallcap_min_turnover_hkd cleanly while preserving missing-data smallcaps
        with tempfile.TemporaryDirectory() as tmpdir:
            c_low_sc = screener.StockCandidate(
                ticker="8451.HK",
                display_code="8451",
                name="假量細價股",
                close=0.5,
                pct_change=8.0,
                vol_ratio=4.5,
                tv_url=screener.build_tradingview_url("8451.HK", "HK"),
                trade_date="2026-12-31",
                avg_turnover_20d=400_000.0,
                turnover_today=900_000.0,
                from_extra_pool=True,
            )
            c_ok_sc = screener.StockCandidate(
                ticker="2535.HK",
                display_code="2535",
                name="泓基集团",
                close=0.59,
                pct_change=9.2,
                vol_ratio=3.4,
                tv_url=screener.build_tradingview_url("2535.HK", "HK"),
                trade_date="2026-12-31",
                avg_turnover_20d=3_200_000.0,
                turnover_today=4_500_000.0,
                from_extra_pool=True,
            )
            c_missing_sc = screener.StockCandidate(
                ticker="8452.HK",
                display_code="8452",
                name="缺額細價股",
                close=0.8,
                pct_change=5.0,
                vol_ratio=2.1,
                tv_url=screener.build_tradingview_url("8452.HK", "HK"),
                trade_date="2026-12-31",
                avg_turnover_20d=None,
                turnover_today=None,
                from_extra_pool=True,
            )
            snap = screener.export_hk_dashboard_snapshot(
                trade_date="2026-12-31",
                scanned_count=225,
                candidates=[c_low_sc, c_ok_sc, c_missing_sc],
                market_regime={"regime": "BULL", "labelZh": "🟢 牛市順風"},
                backtest_summary={"ok": False},
                data_map={},
                output_dir=tmpdir,
                smallcap_min_turnover_hkd=2_000_000.0,
            )
            tickers_out = [c["ticker"] for c in snap["candidates"]]
            self.assertNotIn("8451.HK", tickers_out)
            self.assertIn("2535.HK", tickers_out)
            self.assertIn("8452.HK", tickers_out)
            self.assertEqual(snap["meta"]["smallcapMinTurnoverHkd"], 2_000_000.0)

    def test_hkex_urls_prefix_alignment_and_frontend_contract(self) -> None:
        # 1. Backend prefix/suffix alignment (SEHK: / HKG: / HKEX: / .HK / .HKG)
        cases = [
            ("SEHK:0700", "0700.HK", "HKEX:700", "00700", "700"),
            ("SEHK: 0005", "0005.HK", "HKEX:5", "00005", "5"),
            ("HKG:9988.HKG", "9988.HK", "HKEX:9988", "09988", "9988"),
            ("0700.HKG", "0700.HK", "HKEX:700", "00700", "700"),
            ("HKEX:2535", "2535.HK", "HKEX:2535", "02535", "2535"),
        ]
        for raw, exp_yf, exp_tv, exp_code5, exp_sym in cases:
            self.assertEqual(screener._normalize_hk_ticker(raw), exp_yf)
            self.assertEqual(
                screener.build_tradingview_url(raw, "HK"),
                f"https://www.tradingview.com/chart/?symbol={exp_tv}",
            )
            self.assertEqual(
                screener.build_hkex_news_url(raw),
                f"https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh&stockCode={exp_code5}",
            )
            self.assertEqual(
                screener.build_hkex_quote_url(raw),
                f"https://www.hkex.com.hk/Market-Data/Securities-Prices/Equities/Equities-Quote?sym={exp_sym}&sc_lang=zh-HK",
            )

        self.assertEqual(screener.EXCHANGE_TO_TV.get("SEHK"), "HKEX")
        self.assertEqual(screener.EXCHANGE_TO_TV.get("HKG"), "HKEX")
        self.assertEqual(screener.EXCHANGE_TO_TV.get("HKEX"), "HKEX")

        for bad in ("SEHK:0000", "HKG:0000.HKG", "INVALID", ""):
            self.assertIsNone(screener._normalize_hk_ticker(bad))
            self.assertEqual(screener.build_hkex_news_url(bad), "")
            self.assertEqual(screener.build_hkex_quote_url(bad), "")

        # 2. docs/index.html favicon + cache-busting + staleness banner slot
        repo_root = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(repo_root, "docs", "index.html"), encoding="utf-8") as f:
            html_text = f.read()
        self.assertIn('rel="icon"', html_text)
        self.assertIn("data:image/svg+xml,", html_text)
        self.assertIn("styles.css?v=7", html_text)
        self.assertIn("app.js?v=10", html_text)
        self.assertIn('id="hkExtraStaleBanner"', html_text)

        # 3. JavaScriptCore parity verification for docs/app.js (when jsc is installed on macOS)
        jsc_path = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"
        if os.path.isfile(jsc_path):
            import subprocess

            js_probe = r"""
            var window = { location: { protocol: "file:", origin: "null" }, addEventListener: function() {} };
            var document = { getElementById: function() { return null; }, addEventListener: function() {}, querySelectorAll: function() { return []; } };
            var navigator = { userAgent: "" };
            load("docs/app.js");
            var t = window.__WAR_ROOM_TEST__;
            function assertEq(a, b, msg) {
              if (a !== b) throw new Error(msg + ": got " + JSON.stringify(a) + ", want " + JSON.stringify(b));
            }
            assertEq(t.normalizeHkTicker("SEHK:0700"), "0700.HK", "SEHK prefix");
            assertEq(t.normalizeHkTicker("HKG:9988.HKG"), "9988.HK", "HKG prefix + suffix");
            assertEq(t.normalizeHkTicker("0005.HKG"), "0005.HK", ".HKG suffix");
            assertEq(t.normalizeTradingViewSymbol("SEHK:0700"), "HKEX:700", "TV SEHK");
            assertEq(t.normalizeTradingViewSymbol("HKG:9988.HKG"), "HKEX:9988", "TV HKG");
            assertEq(t.normalizeTradingViewSymbol("SEHK:0000"), "", "reject zero SEHK");
            assertEq(t.buildHkexNewsUrl("SEHK:700"), "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh&stockCode=00700", "HKEXnews URL");
            assertEq(t.buildHkexQuoteUrl("HKG:0005.HKG"), "https://www.hkex.com.hk/Market-Data/Securities-Prices/Equities/Equities-Quote?sym=5&sc_lang=zh-HK", "HKEX quote URL");
            var sFresh = t.evaluateHkExtraStaleness({ meta: { tradeDate: "2026-12-31" } }, { _syncMeta: { sourceScanDate: "2026-12-28" } }, 3);
            assertEq(sFresh.isStale, false, "3 trading days not stale");
            var sStale = t.evaluateHkExtraStaleness({ meta: { tradeDate: "2026-12-31" } }, { _syncMeta: { sourceScanDate: "2026-12-24" } }, 3);
            assertEq(sStale.isStale, true, "4 trading days stale");
            assertEq(sStale.tradingDaysLag, 4, "4 trading days lag");
            print("JSC_OK");
            """
            proc = subprocess.run(
                [jsc_path, "-e", js_probe],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"jsc test failed: {proc.stderr}\n{proc.stdout}")
            self.assertIn("JSC_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
