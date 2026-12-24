"""Unit tests for AutoStockScreener HK module upgrades (screener.py).

Uses real pandas/numpy/bs4 when installed, and falls back to a minimal stdlib
compatibility shim so the suite also runs in zero-dependency local Python setups.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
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


if __name__ == "__main__":
    unittest.main()
