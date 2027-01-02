"""Offline unit tests for US options logic in screener.py.

Uses real pandas/numpy/bs4/requests/yfinance when installed, and falls back to a
minimal stdlib compatibility shim so the suite runs 100% offline in zero-dependency
Python environments (no live Yahoo Finance / Telegram / cloud calls).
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
    """Install/augment lightweight stdlib stubs only when third-party deps are unavailable."""
    try:
        import bs4  # noqa: F401
        import numpy  # noqa: F401
        import pandas  # noqa: F401
        import requests  # noqa: F401
        import yfinance  # noqa: F401

        if getattr(pandas, "__file__", None):
            return False
    except ImportError:
        pass

    # If another test module (e.g. test_hk_module.py) already installed stdlib stubs,
    # augment its classes in-place so both test suites share identical stub types.
    if "pandas" in sys.modules and not getattr(sys.modules["pandas"], "__file__", None):
        pd_existing = sys.modules["pandas"]

        def _is_missing_existing(v) -> bool:
            return v is None or (isinstance(v, float) and math.isnan(v))

        orig_series = pd_existing.Series
        orig_df = pd_existing.DataFrame
        orig_ts = pd_existing.Timestamp

        class _StrAcc:
            def __init__(self, seq):
                self._seq = seq

            def upper(self):
                return orig_series([str(x).upper() for x in self._seq])

        if not hasattr(orig_series, "str"):
            orig_series.str = property(lambda self: _StrAcc(self._vals))
        if not hasattr(orig_series, "__iter__"):
            orig_series.__iter__ = lambda self: iter(self._vals)
        if not hasattr(orig_series, "fillna"):
            orig_series.fillna = lambda self, val: orig_series([val if _is_missing_existing(v) else v for v in self._vals])
        if not hasattr(orig_series, "sum"):
            orig_series.sum = lambda self: sum(float(v) for v in self._vals if not _is_missing_existing(v))

        def _s_binop(self, other, fn):
            if isinstance(other, orig_series):
                return orig_series([fn(a, b) for a, b in zip(self._vals, other._vals)])
            return orig_series([fn(a, other) for a in self._vals])

        orig_series.__gt__ = lambda self, o: _s_binop(self, o, lambda a, b: False if (_is_missing_existing(a) or _is_missing_existing(b)) else a > b)
        orig_series.__ge__ = lambda self, o: _s_binop(self, o, lambda a, b: False if (_is_missing_existing(a) or _is_missing_existing(b)) else a >= b)
        orig_series.__lt__ = lambda self, o: _s_binop(self, o, lambda a, b: False if (_is_missing_existing(a) or _is_missing_existing(b)) else a < b)
        orig_series.__le__ = lambda self, o: _s_binop(self, o, lambda a, b: False if (_is_missing_existing(a) or _is_missing_existing(b)) else a <= b)
        orig_series.__eq__ = lambda self, o: _s_binop(self, o, lambda a, b: a == b)
        orig_series.__and__ = lambda self, o: _s_binop(self, o, lambda a, b: bool(a) and bool(b))
        orig_series.__or__ = lambda self, o: _s_binop(self, o, lambda a, b: bool(a) or bool(b))
        orig_series.__truediv__ = lambda self, o: _s_binop(self, o, lambda a, b: float(a) / float(b))
        orig_series.__getitem__ = (
            lambda self, mask: orig_series([v for v, m in zip(self._vals, mask._vals) if bool(m)])
            if isinstance(mask, orig_series)
            else (
                orig_series([v for v, m in zip(self._vals, mask) if bool(m)])
                if isinstance(mask, list)
                else self._vals[mask]
            )
        )

        orig_df_init = orig_df.__init__

        def _df_init(self, data=None, index=None):
            if data is None:
                orig_df_init(self, {}, index=[])
            elif isinstance(data, list):
                keys = []
                for row in data:
                    for k in row.keys():
                        if k not in keys:
                            keys.append(k)
                cols = {k: [row.get(k) for row in data] for k in keys}
                orig_df_init(self, cols, index=index if index is not None else list(range(len(data))))
            else:
                orig_df_init(self, data, index=index)

        orig_df.__init__ = _df_init
        orig_df.copy = lambda self: orig_df({k: list(v) for k, v in self._data.items()}, index=list(self.index))
        orig_df.get = lambda self, key, default=None: orig_series(self._data[key]) if key in self._data else default

        def _df_getitem(self, key):
            if isinstance(key, orig_series):
                keep = [i for i, flag in enumerate(key._vals) if bool(flag)]
                new_cols = {k: [v[i] for i in keep] for k, v in self._data.items()}
                new_idx = [self.index[i] for i in keep]
                return orig_df(new_cols, index=new_idx)
            return orig_series(self._data[key])

        def _df_setitem(self, key, value):
            self._data[key] = list(value._vals) if isinstance(value, orig_series) else list(value)
            if key not in self.columns:
                self.columns.append(key)

        def _df_iterrows(self):
            for i, idx in enumerate(self.index):
                yield idx, {k: v[i] for k, v in self._data.items()}

        orig_df.__getitem__ = _df_getitem
        orig_df.__setitem__ = _df_setitem
        orig_df.iterrows = _df_iterrows

        orig_ts_init = orig_ts.__init__

        def _ts_init(self, *args):
            if len(args) > 1:
                orig_ts_init(self, datetime(*args))
            else:
                orig_ts_init(self, args[0])

        orig_ts.__init__ = _ts_init
        if not hasattr(orig_ts, "__add__"):
            orig_ts.__add__ = lambda self, delta: orig_ts(self._dt + delta)

        orig_to_numeric = pd_existing.to_numeric

        def _safe_to_numeric(arg, errors="coerce"):
            if isinstance(arg, orig_series):
                return orig_series(
                    [float("nan") if (v is None or isinstance(v, bool)) else orig_to_numeric([v], errors=errors)._vals[0] for v in arg._vals]
                )
            if isinstance(arg, (list, tuple)):
                return orig_series(
                    [float("nan") if (v is None or isinstance(v, bool)) else orig_to_numeric([v], errors=errors)._vals[0] for v in arg]
                )
            if arg is None or isinstance(arg, bool):
                return float("nan")
            try:
                return float(arg)
            except (TypeError, ValueError):
                return float("nan")

        pd_existing.to_numeric = _safe_to_numeric
        orig_series.__init__ = (lambda old_init: lambda self, vals, index=None: old_init(self, vals))(orig_series.__init__)

        yf_mod = sys.modules.get("yfinance")
        if yf_mod is not None and not hasattr(yf_mod, "Ticker"):
            yf_mod.Ticker = object
        return True

    # --- numpy stub ---
    np_mod = sys.modules.get("numpy") or types.ModuleType("numpy")
    np_mod.nan = float("nan")
    np_mod.inf = float("inf")
    np_mod.isnan = math.isnan
    np_mod.isinf = math.isinf
    np_mod.isfinite = math.isfinite
    sys.modules["numpy"] = np_mod

    # --- pandas stub (superset compatible with test_hk_module.py in any import order) ---
    pd_mod = types.ModuleType("pandas")

    def _is_missing(v) -> bool:
        if v is None:
            return True
        if isinstance(v, float) and math.isnan(v):
            return True
        return False

    class _ILoc:
        def __init__(self, seq):
            self._seq = seq

        def __getitem__(self, idx):
            if isinstance(idx, slice):
                return _Series(self._seq[idx])
            return self._seq[idx]

    class _StrAccessor:
        def __init__(self, seq):
            self._seq = seq

        def upper(self):
            return _Series([str(x).upper() for x in self._seq])

    class _EWM:
        def __init__(self, vals, span):
            self._vals = vals
            self._alpha = 2.0 / (span + 1.0)

        def mean(self):
            out = []
            prev = None
            for v in self._vals:
                fv = float(v)
                prev = fv if prev is None else (self._alpha * fv + (1.0 - self._alpha) * prev)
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
                    chunk = [float(x) for x in self._vals[i + 1 - self._window : i + 1]]
                    out.append(sum(chunk) / self._window)
            return _Series(out)

    class _Series:
        def __init__(self, vals, index=None):
            self._vals = list(vals)
            self.index = list(index) if index is not None else list(range(len(self._vals)))

        @property
        def iloc(self):
            return _ILoc(self._vals)

        @property
        def str(self):
            return _StrAccessor(self._vals)

        @property
        def empty(self):
            return len(self._vals) == 0

        def __len__(self):
            return len(self._vals)

        def __iter__(self):
            return iter(self._vals)

        def __getitem__(self, idx):
            if isinstance(idx, _Series):
                return _Series([v for v, m in zip(self._vals, idx._vals) if bool(m)])
            if isinstance(idx, list):
                return _Series([v for v, m in zip(self._vals, idx) if bool(m)])
            return self._vals[idx]

        def tolist(self):
            return list(self._vals)

        def astype(self, typ):
            if typ is str:
                return _Series([str(v) for v in self._vals], index=self.index)
            return _Series([typ(v) for v in self._vals], index=self.index)

        def tail(self, n):
            return _Series(self._vals[-n:], index=self.index[-n:])

        def dropna(self):
            keep = [(i, v) for i, v in zip(self.index, self._vals) if not _is_missing(v)]
            return _Series([v for _, v in keep], index=[i for i, _ in keep])

        def fillna(self, val):
            return _Series([val if _is_missing(v) else v for v in self._vals], index=self.index)

        def replace(self, to_replace, value):
            targets = set(to_replace) if isinstance(to_replace, (list, tuple, set)) else {to_replace}
            return _Series([value if v in targets else v for v in self._vals], index=self.index)

        def mean(self):
            nums = [float(v) for v in self._vals if not _is_missing(v)]
            return sum(nums) / len(nums) if nums else float("nan")

        def max(self):
            return max(self._vals)

        def min(self):
            return min(self._vals)

        def sum(self):
            return sum(float(v) for v in self._vals if not _is_missing(v))

        def ewm(self, span=50, adjust=False):
            return _EWM(self._vals, span)

        def rolling(self, window=200):
            return _Rolling(self._vals, window)

        def _binop(self, other, fn):
            if isinstance(other, _Series):
                return _Series([fn(a, b) for a, b in zip(self._vals, other._vals)], index=self.index)
            return _Series([fn(a, other) for a in self._vals], index=self.index)

        def __gt__(self, other):
            return self._binop(other, lambda a, b: False if (_is_missing(a) or _is_missing(b)) else a > b)

        def __ge__(self, other):
            return self._binop(other, lambda a, b: False if (_is_missing(a) or _is_missing(b)) else a >= b)

        def __lt__(self, other):
            return self._binop(other, lambda a, b: False if (_is_missing(a) or _is_missing(b)) else a < b)

        def __le__(self, other):
            return self._binop(other, lambda a, b: False if (_is_missing(a) or _is_missing(b)) else a <= b)

        def __eq__(self, other):
            return self._binop(other, lambda a, b: a == b)

        def __and__(self, other):
            return self._binop(other, lambda a, b: bool(a) and bool(b))

        def __or__(self, other):
            return self._binop(other, lambda a, b: bool(a) or bool(b))

        def __truediv__(self, other):
            return self._binop(other, lambda a, b: float(a) / float(b))

        def __mul__(self, other):
            return self._binop(other, lambda a, b: float(a) * float(b))

    class _DataFrame:
        def __init__(self, data=None, index=None):
            if data is None:
                self._cols = {}
                self.index = []
            elif isinstance(data, list):
                keys = []
                for row in data:
                    for k in row.keys():
                        if k not in keys:
                            keys.append(k)
                self._cols = {k: [row.get(k) for row in data] for k in keys}
                self.index = list(index) if index is not None else list(range(len(data)))
            else:
                self._cols = {k: list(v) for k, v in data.items()}
                n = len(next(iter(self._cols.values()), []))
                self.index = list(index) if index is not None else list(range(n))

        @property
        def columns(self):
            return list(self._cols.keys())

        @property
        def empty(self):
            return len(self) == 0

        def __len__(self):
            return len(self.index)

        def copy(self):
            return _DataFrame({k: list(v) for k, v in self._cols.items()}, index=list(self.index))

        def get(self, key, default=None):
            if key in self._cols:
                return _Series(self._cols[key], index=self.index)
            return default

        def __getitem__(self, key):
            if isinstance(key, _Series):
                keep = [i for i, flag in enumerate(key._vals) if bool(flag)]
                new_cols = {k: [v[i] for i in keep] for k, v in self._cols.items()}
                new_idx = [self.index[i] for i in keep]
                return _DataFrame(new_cols, index=new_idx)
            return _Series(self._cols[key], index=self.index)

        def __setitem__(self, key, value):
            if isinstance(value, _Series):
                self._cols[key] = list(value._vals)
            else:
                self._cols[key] = list(value)

        def iterrows(self):
            for i, idx in enumerate(self.index):
                yield idx, {k: v[i] for k, v in self._cols.items()}

    def _to_numeric(arg, errors="coerce"):
        def _conv(v):
            if v is None or isinstance(v, bool):
                return float("nan")
            try:
                return float(v)
            except (TypeError, ValueError):
                return float("nan")

        if isinstance(arg, _Series):
            return _Series([_conv(v) for v in arg._vals], index=arg.index)
        if isinstance(arg, (list, tuple)):
            return _Series([_conv(v) for v in arg])
        return _conv(arg)

    class _Timestamp:
        def __init__(self, *args):
            if len(args) == 1:
                val = args[0]
                if isinstance(val, _Timestamp):
                    self._dt = val._dt
                elif isinstance(val, datetime):
                    self._dt = val
                elif isinstance(val, date):
                    self._dt = datetime(val.year, val.month, val.day)
                else:
                    self._dt = datetime.strptime(str(val)[:10], "%Y-%m-%d")
            else:
                self._dt = datetime(*args)

        def strftime(self, fmt):
            return self._dt.strftime(fmt)

        def normalize(self):
            return _Timestamp(self._dt.date())

        def date(self):
            return self._dt.date()

        def __add__(self, delta):
            return _Timestamp(self._dt + delta)

        def __lt__(self, other):
            other_dt = other._dt if isinstance(other, _Timestamp) else other
            return self._dt < other_dt

        def __le__(self, other):
            other_dt = other._dt if isinstance(other, _Timestamp) else other
            return self._dt <= other_dt

        def __gt__(self, other):
            other_dt = other._dt if isinstance(other, _Timestamp) else other
            return self._dt > other_dt

        def __ge__(self, other):
            other_dt = other._dt if isinstance(other, _Timestamp) else other
            return self._dt >= other_dt

        def __eq__(self, other):
            other_dt = other._dt if isinstance(other, _Timestamp) else other
            return self._dt == other_dt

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

    pd_mod.Series = _Series
    pd_mod.DataFrame = _DataFrame
    pd_mod.Timestamp = _Timestamp
    pd_mod.to_numeric = _to_numeric
    pd_mod.bdate_range = _bdate_range
    pd_mod.notna = lambda v: not _is_missing(v)
    sys.modules["pandas"] = pd_mod

    # --- BeautifulSoup minimal table parser stub (compatible with test_hk_module.py) ---
    if "bs4" not in sys.modules:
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
        sys.modules["bs4"] = bs4_mod

    # --- requests & yfinance stubs ---
    req_mod = sys.modules.get("requests") or types.ModuleType("requests")
    if not hasattr(req_mod, "get"):
        req_mod.get = lambda *a, **kw: None
    if not hasattr(req_mod, "post"):
        req_mod.post = lambda *a, **kw: None
    sys.modules["requests"] = req_mod

    yf_mod = sys.modules.get("yfinance") or types.ModuleType("yfinance")
    if not hasattr(yf_mod, "Ticker"):
        yf_mod.Ticker = object
    if not hasattr(yf_mod, "download"):
        yf_mod.download = lambda *a, **kw: None
    sys.modules["yfinance"] = yf_mod

    return True


_USING_STUBS = _install_stdlib_stubs_if_needed()

import pandas as pd  # noqa: E402
import screener  # noqa: E402


class _FakeNaT(datetime):
    """Mimic pandas.NaT (subclasses datetime, NaT != NaT, .date() raises ValueError)."""

    def __eq__(self, other: object) -> bool:
        return False

    def __ne__(self, other: object) -> bool:
        return True

    def date(self) -> date:
        raise ValueError("NaTType does not support date")


def _make_ohlcv_df(n: int = 80, start_price: float = 100.0, step: float = 0.25) -> pd.DataFrame:
    """Build deterministic positive OHLCV DataFrame for offline profile tests."""
    closes = [start_price + i * step for i in range(n)]
    opens = [c - 0.3 for c in closes]
    highs = [c + 0.8 for c in closes]
    lows = [c - 0.8 for c in closes]
    vols = [2_000_000.0] * n
    vols[-1] = 4_200_000.0
    start_dt = date(2026, 9, 1)
    idx = [pd.Timestamp(start_dt.year, start_dt.month, start_dt.day) + timedelta(days=i) for i in range(n)]
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols},
        index=idx,
    )


class TestUSOptionsAuditFixes(unittest.TestCase):
    # ------------------------------------------------------------------
    # 1. Bid/Ask/LastPrice mid-price, crossed quotes & wide spread filter
    # ------------------------------------------------------------------
    def test_unusual_call_rejects_crossed_wide_and_ask_only_quotes(self) -> None:
        ref = date(2026, 12, 18)
        calls_df = pd.DataFrame(
            [
                # Huge notional but CROSSED quote (bid > ask) -> MUST be rejected
                {
                    "strike": 105.0,
                    "bid": 5.00,
                    "ask": 4.20,
                    "lastPrice": 4.60,
                    "volume": 5000,
                    "openInterest": 500,
                    "impliedVolatility": 0.45,
                    "contractSize": "REGULAR",
                },
                # Huge notional but EXTREME WIDE spread (> 50%: bid=0.50, ask=2.00 -> 120% spread) -> MUST be rejected
                {
                    "strike": 106.0,
                    "bid": 0.50,
                    "ask": 2.00,
                    "lastPrice": 1.20,
                    "volume": 8000,
                    "openInterest": 400,
                    "impliedVolatility": 0.50,
                    "contractSize": "REGULAR",
                },
                # Phantom ask-only stub quote (bid=0, ask=6.00, lastPrice=0) -> MUST be rejected
                {
                    "strike": 107.0,
                    "bid": 0.0,
                    "ask": 6.00,
                    "lastPrice": 0.0,
                    "volume": 4000,
                    "openInterest": 200,
                    "impliedVolatility": 0.42,
                    "contractSize": "REGULAR",
                },
                # Valid tight two-sided quote (mid = 3.10, spread = 6.5%) -> MUST win
                {
                    "strike": 108.0,
                    "bid": 3.00,
                    "ask": 3.20,
                    "lastPrice": 3.18,
                    "volume": 600,
                    "openInterest": 200,
                    "impliedVolatility": 0.40,
                    "contractSize": "REGULAR",
                },
            ]
        )
        res = screener._find_top_unusual_call(
            [("2027-01-15", 28, calls_df)],
            spot_price=100.0,
            hv20_pct=35.0,
            earnings_date="2027-01-10",
            ref_date=ref,
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.strike, 108.0)
        self.assertEqual(res.last_price, 3.10)  # Uses mid-price
        self.assertEqual(res.liquidity, "TIGHT")
        self.assertEqual(res.side_bias, "BUY_LEAN")
        self.assertTrue(res.crosses_earnings)
        self.assertIn("IV Crush", res.earnings_warning or "")

    def test_unusual_call_liquidity_tier_prefers_tight_over_lastprice_fallback_and_wide(self) -> None:
        ref = date(2026, 12, 18)
        calls_df = pd.DataFrame(
            [
                # Wide acceptable quote (spread = 33.3%, tier 0), larger notional
                {
                    "strike": 105.0,
                    "bid": 2.00,
                    "ask": 2.80,
                    "lastPrice": 2.40,
                    "volume": 2000,
                    "openInterest": 500,
                    "impliedVolatility": 0.45,
                },
                # Missing bid/ask after-hours fallback (tier 1), huge notional
                {
                    "strike": 106.0,
                    "bid": 0.0,
                    "ask": 0.0,
                    "lastPrice": 3.00,
                    "volume": 3000,
                    "openInterest": 500,
                    "impliedVolatility": 0.45,
                },
                # Tight two-sided quote (spread = 6.5%, tier 2), smaller notional -> MUST win
                {
                    "strike": 107.0,
                    "bid": 3.00,
                    "ask": 3.20,
                    "lastPrice": 3.10,
                    "volume": 500,
                    "openInterest": 150,
                    "impliedVolatility": 0.45,
                },
            ]
        )
        res = screener._find_top_unusual_call(
            [("2027-01-15", 28, calls_df)],
            spot_price=100.0,
            hv20_pct=35.0,
            ref_date=ref,
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.strike, 107.0)

        # Without the tight quote, after-hours lastPrice fallback (tier 1) beats wide quote (tier 0)
        no_tight_df = pd.DataFrame(
            [
                {"strike": 105.0, "bid": 2.00, "ask": 2.80, "lastPrice": 2.40, "volume": 2000, "openInterest": 500},
                {"strike": 106.0, "bid": 0.0, "ask": 0.0, "lastPrice": 3.00, "volume": 600, "openInterest": 200},
            ]
        )
        res2 = screener._find_top_unusual_call(
            [("2027-01-15", 28, no_tight_df)],
            spot_price=100.0,
            ref_date=ref,
        )
        self.assertIsNotNone(res2)
        self.assertEqual(res2.strike, 106.0)
        self.assertEqual(res2.last_price, 3.00)
        self.assertIsNone(res2.spread_pct)

    def test_missing_optional_columns_do_not_crash(self) -> None:
        """DataFrames lacking bid/ask/impliedVolatility columns must still evaluate cleanly."""
        ref = date(2026, 12, 18)
        minimal_df = pd.DataFrame(
            [
                {"strike": 105.0, "lastPrice": 2.50, "volume": 800, "openInterest": 200},
            ]
        )
        res = screener._find_top_unusual_call(
            [("2027-01-15", 28, minimal_df)],
            spot_price=100.0,
            ref_date=ref,
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.last_price, 2.50)
        self.assertIsNone(res.bid)
        self.assertIsNone(res.ask)
        self.assertIsNone(res.iv_pct)
        self.assertIsNone(res.iv_hv_ratio)

    def test_small_otm_filters_wide_spread_and_crossed_quotes(self) -> None:
        ref = date(2026, 12, 18)
        df = pd.DataFrame(
            [
                # Real-world toxic wide spread (>100%, bid=0.55, ask=2.00) -> MUST be rejected
                {
                    "strike": 105.0,
                    "bid": 0.55,
                    "ask": 2.00,
                    "lastPrice": 1.12,
                    "volume": 5000,
                    "openInterest": 300,
                    "impliedVolatility": 0.55,
                },
                # Crossed quote -> MUST be rejected
                {
                    "strike": 104.0,
                    "bid": 2.20,
                    "ask": 1.80,
                    "lastPrice": 2.00,
                    "volume": 4000,
                    "openInterest": 300,
                    "impliedVolatility": 0.55,
                },
                # Clean tight small OTM contract -> MUST win
                {
                    "strike": 106.0,
                    "bid": 1.45,
                    "ask": 1.55,
                    "lastPrice": 1.52,
                    "volume": 900,
                    "openInterest": 200,
                    "impliedVolatility": 0.48,
                },
            ]
        )
        top_small = screener._find_top_small_otm_call(
            [("2027-01-08", 21, df)],
            spot_price=100.0,
            hv20_pct=40.0,
            ref_date=ref,
        )
        self.assertIsNotNone(top_small)
        self.assertEqual(top_small.strike, 106.0)
        self.assertEqual(top_small.last_price, 1.50)

        picks = screener._extract_small_otm_picks(
            [("2027-01-08", 21, df)],
            spot_price=100.0,
            side="CALL",
            limit=3,
            hv20_pct=40.0,
            ref_date=ref,
        )
        self.assertEqual(len(picks), 1)
        self.assertEqual(picks[0]["strike"], 106.0)

    # ------------------------------------------------------------------
    # 2. IV / HV missing-value & inf/NaN defensive guards
    # ------------------------------------------------------------------
    def test_parse_iv_pct_and_inf_nan_guards_in_selectors(self) -> None:
        for bad in (None, float("nan"), float("inf"), float("-inf"), -0.5, 0.0, 0.005, 0.01, 51.0, True, "bad"):
            self.assertIsNone(screener._parse_iv_pct(bad), f"Expected None for raw IV {bad!r}")
        self.assertEqual(screener._parse_iv_pct(0.456), 45.6)

        ref = date(2026, 12, 18)
        calls_df = pd.DataFrame(
            [
                # Infinite volume & infinite OI must be scrubbed, never raise OverflowError
                {
                    "strike": 105.0,
                    "bid": 2.00,
                    "ask": 2.10,
                    "lastPrice": 2.05,
                    "volume": float("inf"),
                    "openInterest": float("inf"),
                    "impliedVolatility": float("inf"),
                },
                # Valid volume/OI but inf IV and NaN HV20 -> contract still works with iv_pct=None, UNKNOWN label
                {
                    "strike": 106.0,
                    "bid": 2.40,
                    "ask": 2.60,
                    "lastPrice": 2.50,
                    "volume": 600,
                    "openInterest": 200,
                    "impliedVolatility": float("inf"),
                },
            ]
        )
        res = screener._find_top_unusual_call(
            [("2027-01-15", 28, calls_df)],
            spot_price=100.0,
            hv20_pct=float("nan"),
            ref_date=ref,
        )
        self.assertIsNotNone(res)
        self.assertEqual(res.strike, 106.0)
        self.assertIsNone(res.iv_pct)
        self.assertIsNone(res.iv_hv_ratio)
        self.assertEqual(res.iv_verdict_zh, "波幅數據不足")

    def test_dashboard_profile_handles_inf_nan_and_negative_option_fields(self) -> None:
        ref = date(2026, 12, 18)
        ohlcv = _make_ohlcv_df(80)
        calls_df = pd.DataFrame(
            [
                {
                    "strike": 115.0,
                    "bid": 6.40,
                    "ask": 6.60,
                    "lastPrice": 6.50,
                    "volume": 400,
                    "openInterest": 2000,
                    "impliedVolatility": float("inf"),
                },
                {
                    "strike": 125.0,
                    "bid": float("nan"),
                    "ask": float("inf"),
                    "lastPrice": float("inf"),
                    "volume": float("inf"),
                    "openInterest": -100,
                    "impliedVolatility": -0.2,
                },
            ]
        )
        puts_df = pd.DataFrame(
            [
                {
                    "strike": 124.0,
                    "bid": 6.00,
                    "ask": 6.20,
                    "lastPrice": 6.10,
                    "volume": 300,
                    "openInterest": 1800,
                    "impliedVolatility": 0.42,
                }
            ]
        )
        prof = screener._build_ticker_dashboard_profile(
            ticker="TEST",
            name="Test Corp",
            tv_url="https://www.tradingview.com/chart/?symbol=NASDAQ:TEST",
            df=ohlcv,
            full_chains=[("2027-01-15", 28, calls_df, puts_df)],
            is_five_dim=True,
            earnings_date="2027-01-12",
            ref_date=ref,
        )
        self.assertIsNotNone(prof)
        self.assertEqual(prof["totalCallVol"], 400)  # inf row ignored
        self.assertEqual(prof["totalPutVol"], 300)
        self.assertEqual(prof["repIvPct"], 42.0)  # fell back from invalid Call IV to valid Put IV
        self.assertEqual(prof["earningsDate"], "2027-01-12")
        self.assertEqual(prof["daysToEarnings"], 25)
        self.assertTrue(prof["swingCall"]["crossesEarnings"])
        self.assertTrue(prof["swingPut"]["crossesEarnings"])

    # ------------------------------------------------------------------
    # 3. Cross-earnings DTE tagging, parsing, timezone & swing preference
    # ------------------------------------------------------------------
    def test_swing_call_and_put_prefer_non_earnings_expiry(self) -> None:
        ref = date(2026, 12, 18)
        # Earnings is 2027-01-16 (29 days away).
        # Expiry 1: 2027-01-15 (28 DTE) -> BEFORE earnings (safe)
        # Expiry 2: 2027-01-22 (35 DTE) -> AFTER earnings (crosses earnings, slightly closer to 33 DTE)
        call_df = pd.DataFrame(
            [
                {
                    "strike": 96.5,
                    "bid": 6.40,
                    "ask": 6.60,
                    "lastPrice": 6.50,
                    "volume": 120,
                    "openInterest": 500,
                    "impliedVolatility": 0.38,
                }
            ]
        )
        put_df = pd.DataFrame(
            [
                {
                    "strike": 103.5,
                    "bid": 6.40,
                    "ask": 6.60,
                    "lastPrice": 6.50,
                    "volume": 120,
                    "openInterest": 500,
                    "impliedVolatility": 0.38,
                }
            ]
        )
        swing_call = screener._find_swing_itm_call(
            [("2027-01-15", 28, call_df), ("2027-01-22", 35, call_df)],
            spot_price=100.0,
            hv20_pct=35.0,
            earnings_date="2027-01-16",
            ref_date=ref,
        )
        self.assertIsNotNone(swing_call)
        self.assertEqual(swing_call.expiry, "2027-01-15")
        self.assertFalse(swing_call.crosses_earnings)

        swing_put = screener._find_swing_itm_put(
            [("2027-01-15", 28, put_df), ("2027-01-22", 35, put_df)],
            spot_price=100.0,
            hv20_pct=35.0,
            earnings_date="2027-01-16",
            ref_date=ref,
        )
        self.assertIsNotNone(swing_put)
        self.assertEqual(swing_put["expiry"], "2027-01-15")
        self.assertFalse(swing_put["crossesEarnings"])

    def test_fetch_next_earnings_date_handles_dict_df_strings_tz_and_nat(self) -> None:
        ref = date(2026, 12, 18)

        class _FakeTickerDict:
            def __init__(self, cal):
                self.calendar = cal

        # Dict containing past date, NaT, UTC evening timestamp (-> 2027-01-08 EST), and ISO string
        cal_dict = {
            "Earnings Date": [
                date(2026, 10, 20),
                _FakeNaT(2026, 1, 1),
                "2027-01-20",
                datetime(2027, 1, 9, 1, 30, tzinfo=timezone.utc),  # 2027-01-08 20:30 EST
            ]
        }
        with patch.object(screener.yf, "Ticker", return_value=_FakeTickerDict(cal_dict)):
            self.assertEqual(screener._fetch_next_earnings_date("NVDA", ref), "2027-01-08")

        # DataFrame-like .loc calendar (only "Earnings Date" used; "Earnings Average" ignored)
        class _FakeLoc:
            def __init__(self, rows):
                self._rows = rows

            def __getitem__(self, key):
                return self._rows[key]

        class _FakeCalDF:
            empty = False
            index = ["Earnings Date", "Earnings Average"]

            def __init__(self):
                self.loc = _FakeLoc(
                    {
                        "Earnings Date": [_FakeNaT(2026, 1, 1), "2027-01-14T00:00:00Z"],
                        "Earnings Average": [1.85],
                    }
                )

        with patch.object(screener.yf, "Ticker", return_value=_FakeTickerDict(_FakeCalDF())):
            self.assertEqual(screener._fetch_next_earnings_date("AAPL", ref), "2027-01-14")

        # Missing / empty calendar -> None
        with patch.object(screener.yf, "Ticker", return_value=_FakeTickerDict({})):
            self.assertIsNone(screener._fetch_next_earnings_date("SPY", ref))

    def test_fetch_option_chains_in_window_handles_malformed_expiries_and_datetime_ref(self) -> None:
        calls = pd.DataFrame([{"strike": 100.0, "lastPrice": 3.0}])
        puts = pd.DataFrame([{"strike": 100.0, "lastPrice": 2.8}])

        class _FakeChain:
            def __init__(self):
                self.calls = calls
                self.puts = puts

        class _FakeTicker:
            options = ("bad-date", None, "2026-12-20", "2027-01-15", "2027-03-19")

            def option_chain(self, exp):
                return _FakeChain()

        # Passing datetime (not just date) as ref_date must work cleanly
        ref_dt = datetime(2026, 12, 18, 16, 0, tzinfo=timezone(timedelta(hours=-5)))
        with patch.object(screener.yf, "Ticker", return_value=_FakeTicker()):
            chains = screener._fetch_option_chains_in_window("AAPL", ref_dt, min_dte=7, max_dte=45)
        self.assertEqual(len(chains), 1)
        self.assertEqual(chains[0][0], "2027-01-15")
        self.assertEqual(chains[0][1], 28)

    def test_expired_chain_negative_dte_is_skipped(self) -> None:
        calls_df = pd.DataFrame(
            [{"strike": 105.0, "bid": 3.00, "ask": 3.10, "lastPrice": 3.05, "volume": 1000, "openInterest": 200}]
        )
        res = screener._find_top_unusual_call(
            [("2026-12-10", -8, calls_df)],
            spot_price=100.0,
            ref_date=date(2026, 12, 18),
        )
        self.assertIsNone(res)

    # ------------------------------------------------------------------
    # 4. Formatting guards (never emit "nan" or "inf" in Telegram/plain)
    # ------------------------------------------------------------------
    def test_formatters_guard_nan_and_inf_and_show_earnings_warning(self) -> None:
        bad_contract = screener.UnusualCallContract(
            expiry="2027-01-15",
            strike=110.0,
            last_price=2.50,
            volume=1000,
            open_interest=250,
            vol_oi_ratio=4.0,
            est_notional=250_000.0,
            dte=28,
            spread_pct=float("nan"),
            iv_pct=float("inf"),
            iv_hv_ratio=float("inf"),
            crosses_earnings=True,
            earnings_warning="⚠️ 跨財報日",
        )
        tags_html = screener._format_contract_risk_tags_html(bad_contract)
        self.assertNotIn("nan", tags_html.lower())
        self.assertNotIn("inf", tags_html.lower())
        self.assertIn("跨財報", tags_html)

        bad_swing = screener.SwingCallSuggestion(
            expiry="2027-01-15",
            strike=96.0,
            last_price=6.50,
            iv_pct=float("nan"),
            dte=28,
            crosses_earnings=True,
        )
        cand = screener.StockCandidate(
            ticker="NVDA",
            display_code="NVDA",
            name="NVIDIA",
            close=100.0,
            pct_change=3.2,
            vol_ratio=2.1,
            tv_url="https://www.tradingview.com/chart/?symbol=NASDAQ:NVDA",
            trade_date="2026-12-18",
            unusual_call=bad_contract,
            swing_call=bad_swing,
            stop_loss=float("nan"),
            rs_63d_pct=float("inf"),
            ema50_ext_pct=float("nan"),
            is_overextended=True,
        )
        tg_msgs = screener.build_us_dual_radar_telegram_messages(
            candidates=[cand],
            radar_items=[],
            small_otm_items=[],
            scanned_count=500,
            radar_prefiltered=25,
            trade_date="2026-12-18",
        )
        joined_tg = "\n".join(tg_msgs)
        self.assertNotIn("nan", joined_tg.lower())
        self.assertNotIn("inf", joined_tg.lower())
        self.assertNotIn("ATR止損 $", joined_tg)
        self.assertNotIn("乖離", joined_tg)
        self.assertIn("IV <b>N/A</b>", joined_tg)
        self.assertIn("跨財報", joined_tg)

        plain = screener.format_us_dual_radar_plain_report(
            candidates=[cand],
            radar_items=[],
            small_otm_items=[],
            scanned_count=500,
            radar_prefiltered=25,
            trade_date="2026-12-18",
        )
        self.assertNotIn("nan%", plain.lower())
        self.assertNotIn("inf%", plain.lower())
        self.assertIn("IV：N/A", plain)
        self.assertIn("跨財報", plain)

    def test_export_us_dashboard_snapshot_sanitizes_nan_and_inf_strict_json(self) -> None:
        cand = screener.StockCandidate(
            ticker="NVDA",
            display_code="NVDA",
            name="NVIDIA",
            close=100.0,
            pct_change=2.5,
            vol_ratio=1.9,
            tv_url="https://www.tradingview.com/chart/?symbol=NASDAQ:NVDA",
            trade_date="2026-12-18",
            stop_loss=float("nan"),
            rs_63d_pct=float("inf"),
        )
        profiles = {
            "NVDA": {
                "ticker": "NVDA",
                "name": "NVIDIA",
                "close": float("nan"),
                "pctChange": 2.5,
                "burstScore": 80,
                "tvUrl": "https://www.tradingview.com/chart/?symbol=NASDAQ:NVDA",
                "repIvPct": float("inf"),
                "unusualPuts": [],
            }
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(screener, "_load_existing_snapshot", return_value={}):
                payload = screener.export_us_dashboard_snapshot(
                    trade_date="2026-12-18",
                    scanned_count=100,
                    prefiltered_count=10,
                    part1_candidates=[cand],
                    radar2_items=[],
                    radar3_items=[],
                    ticker_profiles=profiles,
                    output_dir=tmpdir,
                )
            json_path = os.path.join(tmpdir, "us_options_data.json")
            with open(json_path, "r", encoding="utf-8") as f:
                raw_text = f.read()
            self.assertNotIn("NaN", raw_text)
            self.assertNotIn("Infinity", raw_text)
            parsed = json.loads(raw_text)
            self.assertIsNone(parsed["radar1"][0]["stopLoss"])
            self.assertIsNone(parsed["radar1"][0]["rs63dPct"])
            self.assertIsNone(parsed["tickers"]["NVDA"]["repIvPct"])
            self.assertIsNone(payload["tickers"]["NVDA"]["close"])

    def test_core_dashboard_tickers_loop_skips_nan_inf_and_nonpositive_rows(self) -> None:
        bad_df = _make_ohlcv_df(30)
        closes = bad_df["Close"].tolist()
        closes[-1] = float("nan")
        bad_df["Close"] = closes

        zero_df = _make_ohlcv_df(30)
        z_closes = zero_df["Close"].tolist()
        z_closes[-1] = 0.0
        zero_df["Close"] = z_closes

        inf_vol_df = _make_ohlcv_df(30)
        ivols = inf_vol_df["Volume"].tolist()
        ivols[-1] = float("inf")
        inf_vol_df["Volume"] = ivols

        data_map = {"SPY": bad_df, "QQQ": zero_df, "IWM": inf_vol_df}
        fetched_tickers = []
        with (
            patch.object(screener, "download_market_data", return_value={}),
            patch.object(
                screener,
                "_fetch_option_chains_in_window",
                side_effect=lambda t, *a, **kw: (fetched_tickers.append(t), [])[1],
            ),
        ):
            r2, r3, pre, scanned, profiles = screener.run_us_unusual_call_radar(
                data_map=data_map,
                universe={},
                exclude_tickers=set(),
                latest_date=None,
                ref_date=date(2026, 12, 18),
            )
        self.assertEqual(fetched_tickers, [])
        self.assertEqual((r2, r3, pre, scanned, profiles), ([], [], 0, 0, {}))


if __name__ == "__main__":
    unittest.main()
