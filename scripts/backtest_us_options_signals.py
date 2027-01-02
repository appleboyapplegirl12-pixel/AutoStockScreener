#!/usr/bin/env python3
"""Offline backtest and expectancy analytics for AutoStockScreener US options signals.

Reads a local `us_options_data.json` snapshot (and optional offline daily price
series JSON via `--prices-json`), computes per-radar and stratified
(CALL vs PUT, IV/HV regime, callFlowPct regime) 1D / 3D / 5D forward return
distributions, win rate, average win/loss ratio, expectancy, realized
mark-to-market stats, and MFE/MAE when multi-point price paths are available.

Strictly offline and read-only on repo data: writes JSON and Markdown reports
only to the configured output directory (default: `artifacts/`), refusing to
write into GitHub Pages `docs/`.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

DEFAULT_HORIZONS: Tuple[int, ...] = (1, 3, 5)
MIN_STAT_SAMPLE_WARN: int = 20

IV_HV_BUCKETS_ORDER: Tuple[str, ...] = (
    "CHEAP (<1.10)",
    "FAIR (1.10-1.40)",
    "EXPENSIVE (>1.40)",
    "UNKNOWN (缺失)",
)
CALL_FLOW_BUCKETS_ORDER: Tuple[str, ...] = (
    "BULLISH (>=60%)",
    "NEUTRAL (40-60%)",
    "BEARISH (<=40%)",
    "UNKNOWN (缺失)",
)
SIDE_ORDER: Tuple[str, ...] = ("CALL", "PUT")

_PUT_DETAIL_RE = re.compile(r"\$\d+(?:\.\d+)?P\b", re.IGNORECASE)
_CALL_DETAIL_RE = re.compile(r"\$\d+(?:\.\d+)?C\b", re.IGNORECASE)


def _to_finite_float(val: Any) -> Optional[float]:
    """Return a finite float or None (rejects bool, None, NaN, Inf, non-numeric)."""
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _to_positive_float(val: Any) -> Optional[float]:
    num = _to_finite_float(val)
    if num is None or num <= 0.0:
        return None
    return num


def _to_nonneg_int(val: Any) -> Optional[int]:
    num = _to_finite_float(val)
    if num is None or num < 0.0:
        return None
    return int(round(num))


def parse_iso_date(val: Any) -> Optional[date]:
    """Safely parse YYYY-MM-DD (or ISO datetime prefix) into a date."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    text = str(val).strip()
    if not text:
        return None
    head = text[:10].replace("/", "-")
    try:
        return date.fromisoformat(head)
    except ValueError:
        return None


def _sanitize_json(obj: Any) -> Any:
    """Recursively scrub NaN/Inf so json.dumps(..., allow_nan=False) never fails."""
    if isinstance(obj, bool) or obj is None:
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json(v) for v in obj]
    return obj


def _percentile(sorted_vals: Sequence[float], q: float) -> Optional[float]:
    """Linear-interpolated percentile on an already-sorted sequence (q in [0, 1])."""
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return sorted_vals[0]
    pos = max(0.0, min(1.0, q)) * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _round_or_none(val: Optional[float], digits: int = 2) -> Optional[float]:
    if val is None or not math.isfinite(val):
        return None
    return round(val, digits)


def infer_direction_and_side(entry: Mapping[str, Any]) -> Tuple[str, str, str]:
    """Return (direction, side, basis) where direction in ('LONG','SHORT'), side in ('CALL','PUT').

    basis is one of: 'explicit', 'source', 'detail', 'default_long'.
    """
    explicit_dir: Optional[str] = None
    explicit_side: Optional[str] = None

    raw_dir = entry.get("direction")
    if raw_dir is not None:
        up = str(raw_dir).strip().upper()
        if up in ("SHORT", "PUT", "BEAR", "SELL"):
            explicit_dir = "SHORT"
        elif up in ("LONG", "CALL", "BULL", "BUY"):
            explicit_dir = "LONG"

    raw_side = entry.get("side")
    if raw_side is not None:
        up = str(raw_side).strip().upper()
        if up in ("PUT", "SHORT", "BEAR"):
            explicit_side = "PUT"
        elif up in ("CALL", "LONG", "BULL"):
            explicit_side = "CALL"

    if explicit_dir is not None or explicit_side is not None:
        final_dir = explicit_dir or ("SHORT" if explicit_side == "PUT" else "LONG")
        final_side = explicit_side or ("PUT" if final_dir == "SHORT" else "CALL")
        return final_dir, final_side, "explicit"

    src = str(entry.get("source") or "").strip().lower()
    if any(tok in src for tok in ("put", "看跌", "做空", "空頭", "bear")):
        return "SHORT", "PUT", "source"

    detail = str(entry.get("detail") or "")
    if _PUT_DETAIL_RE.search(detail):
        return "SHORT", "PUT", "detail"
    if _CALL_DETAIL_RE.search(detail):
        return "LONG", "CALL", "detail"

    return "LONG", "CALL", "default_long"


def infer_direction(entry: Mapping[str, Any]) -> Tuple[str, str]:
    """Backward-compatible wrapper returning (direction, basis)."""
    direction, _, basis = infer_direction_and_side(entry)
    return direction, basis


def classify_iv_hv_bucket(iv_hv_ratio: Optional[float]) -> str:
    val = _to_positive_float(iv_hv_ratio)
    if val is None:
        return "UNKNOWN (缺失)"
    if val < 1.10:
        return "CHEAP (<1.10)"
    if val <= 1.40:
        return "FAIR (1.10-1.40)"
    return "EXPENSIVE (>1.40)"


def classify_call_flow_bucket(call_flow_pct: Optional[float]) -> str:
    val = _to_finite_float(call_flow_pct)
    if val is None or val < 0.0 or val > 100.0:
        return "UNKNOWN (缺失)"
    if val >= 60.0:
        return "BULLISH (>=60%)"
    if val <= 40.0:
        return "BEARISH (<=40%)"
    return "NEUTRAL (40-60%)"


def compute_directional_return_pct(
    entry_price: float,
    exit_price: float,
    direction: str = "LONG",
) -> Optional[float]:
    """Compute direction-adjusted percentage return."""
    ep = _to_positive_float(entry_price)
    xp = _to_positive_float(exit_price)
    if ep is None or xp is None:
        return None
    if str(direction).upper() == "SHORT":
        return ((ep - xp) / ep) * 100.0
    return ((xp - ep) / ep) * 100.0


def compute_return_metrics(returns: Sequence[float]) -> Dict[str, Any]:
    """Compute return distribution, win rate, avg win/loss ratio, and expectancy."""
    clean = [r for r in (_to_finite_float(x) for x in returns) if r is not None]
    n = len(clean)
    if n == 0:
        return {
            "sampleCount": 0,
            "winCount": 0,
            "lossCount": 0,
            "flatCount": 0,
            "winRatePct": None,
            "lossRatePct": None,
            "avgWinPct": None,
            "avgLossPct": None,
            "avgWinLossRatio": None,
            "profitFactor": None,
            "expectancyPct": None,
            "meanReturnPct": None,
            "medianReturnPct": None,
            "stdReturnPct": None,
            "minReturnPct": None,
            "p25ReturnPct": None,
            "p75ReturnPct": None,
            "maxReturnPct": None,
        }

    wins = [r for r in clean if r > 0.0]
    losses = [r for r in clean if r < 0.0]
    flats = [r for r in clean if r == 0.0]

    win_prob = len(wins) / n
    loss_prob = len(losses) / n
    avg_win = (sum(wins) / len(wins)) if wins else None
    avg_loss = (sum(abs(r) for r in losses) / len(losses)) if losses else None

    avg_win_loss_ratio = (
        (avg_win / avg_loss)
        if (avg_win is not None and avg_loss is not None and avg_loss > 0.0)
        else None
    )
    sum_wins = sum(wins)
    sum_abs_losses = sum(abs(r) for r in losses)
    profit_factor = (sum_wins / sum_abs_losses) if sum_abs_losses > 0.0 else None

    # Expectancy = P(win) * AvgWin - P(loss) * AvgLoss (in % per trade)
    expectancy = (win_prob * (avg_win or 0.0)) - (loss_prob * (avg_loss or 0.0))

    sorted_vals = sorted(clean)
    mean_val = sum(clean) / n
    median_val = statistics.median(sorted_vals)
    std_val = statistics.stdev(clean) if n >= 2 else None

    return {
        "sampleCount": n,
        "winCount": len(wins),
        "lossCount": len(losses),
        "flatCount": len(flats),
        "winRatePct": _round_or_none(win_prob * 100.0, 2),
        "lossRatePct": _round_or_none(loss_prob * 100.0, 2),
        "avgWinPct": _round_or_none(avg_win, 4),
        "avgLossPct": _round_or_none(avg_loss, 4),
        "avgWinLossRatio": _round_or_none(avg_win_loss_ratio, 4),
        "profitFactor": _round_or_none(profit_factor, 4),
        "expectancyPct": _round_or_none(expectancy, 4),
        "meanReturnPct": _round_or_none(mean_val, 4),
        "medianReturnPct": _round_or_none(median_val, 4),
        "stdReturnPct": _round_or_none(std_val, 4),
        "minReturnPct": _round_or_none(sorted_vals[0], 4),
        "p25ReturnPct": _round_or_none(_percentile(sorted_vals, 0.25), 4),
        "p75ReturnPct": _round_or_none(_percentile(sorted_vals, 0.75), 4),
        "maxReturnPct": _round_or_none(sorted_vals[-1], 4),
    }


def compute_mfe_mae_for_path(
    entry_price: float,
    future_bars: Sequence[Mapping[str, Any]],
    direction: str = "LONG",
) -> Tuple[Optional[float], Optional[float], str]:
    """Compute (MFE %, MAE %, basis) over a sequence of post-entry bars."""
    ep = _to_positive_float(entry_price)
    if ep is None or not future_bars:
        return None, None, "unavailable"

    is_short = str(direction).upper() == "SHORT"
    fav_excursions: List[float] = []
    adv_excursions: List[float] = []
    used_ohlc = False

    for bar in future_bars:
        c = _to_positive_float(bar.get("close"))
        h = _to_positive_float(bar.get("high"))
        l = _to_positive_float(bar.get("low"))
        if c is None and h is None and l is None:
            continue
        if h is not None or l is not None:
            used_ohlc = True
        fav_px = (l if l is not None else c) if is_short else (h if h is not None else c)
        adv_px = (h if h is not None else c) if is_short else (l if l is not None else c)
        if fav_px is not None:
            fav_pct = ((ep - fav_px) / ep) * 100.0 if is_short else ((fav_px - ep) / ep) * 100.0
            fav_excursions.append(fav_pct)
        if adv_px is not None:
            adv_pct = ((ep - adv_px) / ep) * 100.0 if is_short else ((adv_px - ep) / ep) * 100.0
            adv_excursions.append(adv_pct)

    if not fav_excursions or not adv_excursions:
        return None, None, "unavailable"

    mfe = max(0.0, max(fav_excursions))
    mae = min(0.0, min(adv_excursions))
    basis = "ohlc" if used_ohlc else "close_path"
    return round(mfe, 4), round(mae, 4), basis


def summarize_mfe_mae(
    mfe_vals: Sequence[float],
    mae_vals: Sequence[float],
    bases: Sequence[str],
) -> Dict[str, Any]:
    clean_mfe = [x for x in (_to_finite_float(v) for v in mfe_vals) if x is not None]
    clean_mae = [x for x in (_to_finite_float(v) for v in mae_vals) if x is not None]
    n = min(len(clean_mfe), len(clean_mae))
    if n == 0:
        return {
            "sampleCount": 0,
            "avgMfePct": None,
            "medianMfePct": None,
            "maxMfePct": None,
            "avgMaePct": None,
            "medianMaePct": None,
            "worstMaePct": None,
            "basis": "unavailable",
        }
    unique_bases = sorted({b for b in bases if b and b != "unavailable"})
    basis_str = "+".join(unique_bases) if unique_bases else "close_path"
    return {
        "sampleCount": n,
        "avgMfePct": _round_or_none(sum(clean_mfe) / len(clean_mfe), 4),
        "medianMfePct": _round_or_none(statistics.median(clean_mfe), 4),
        "maxMfePct": _round_or_none(max(clean_mfe), 4),
        "avgMaePct": _round_or_none(sum(clean_mae) / len(clean_mae), 4),
        "medianMaePct": _round_or_none(statistics.median(clean_mae), 4),
        "worstMaePct": _round_or_none(min(clean_mae), 4),
        "basis": basis_str,
    }


def _unwrap_price_mapping(raw_prices: Any) -> Optional[Mapping[str, Any]]:
    """Unwrap optional top-level {"prices": {...}} or {"priceHistory": {...}} containers."""
    if not isinstance(raw_prices, Mapping):
        return None
    for wrap_key in ("prices", "priceHistory", "tickers"):
        inner = raw_prices.get(wrap_key)
        if isinstance(inner, Mapping) and len(raw_prices) <= 4:
            # Confirm inner looks like {TICKER: list|dict} rather than a bar dict
            sample_vals = list(inner.values())[:3]
            if sample_vals and all(isinstance(v, (list, Mapping)) for v in sample_vals):
                return inner
    return raw_prices


def normalize_price_series_map(raw_prices: Any) -> Dict[str, List[Dict[str, Any]]]:
    """Normalize external/embedded price series into {TICKER: [sorted bar dicts]}."""
    unwrapped = _unwrap_price_mapping(raw_prices)
    if not isinstance(unwrapped, Mapping):
        return {}
    out: Dict[str, List[Dict[str, Any]]] = {}
    for sym_raw, series in unwrapped.items():
        sym = str(sym_raw or "").strip().upper()
        if not sym:
            continue
        by_date: Dict[date, Dict[str, Any]] = {}
        if isinstance(series, Mapping):
            # Support { "bars": [...] } or { "history": [...] } nested under ticker
            nested_list = series.get("bars") or series.get("history") or series.get("candles") or series.get("priceHistory")
            if isinstance(nested_list, list):
                series = nested_list
            else:
                for dt_raw, px_raw in series.items():
                    dt = parse_iso_date(dt_raw)
                    if dt is None:
                        continue
                    if isinstance(px_raw, Mapping):
                        c = _to_positive_float(px_raw.get("close"))
                        h = _to_positive_float(px_raw.get("high"))
                        l = _to_positive_float(px_raw.get("low"))
                        if c is None and h is None and l is None:
                            continue
                        by_date[dt] = {"date": dt, "close": c, "high": h, "low": l}
                    else:
                        c = _to_positive_float(px_raw)
                        if c is not None:
                            by_date[dt] = {"date": dt, "close": c, "high": None, "low": None}
        if isinstance(series, list):
            for row in series:
                if not isinstance(row, Mapping):
                    continue
                dt = parse_iso_date(row.get("date") or row.get("tradeDate"))
                if dt is None:
                    continue
                c = _to_positive_float(row.get("close"))
                h = _to_positive_float(row.get("high"))
                l = _to_positive_float(row.get("low"))
                if c is None and h is None and l is None:
                    continue
                by_date[dt] = {"date": dt, "close": c, "high": h, "low": l}
        if by_date:
            out[sym] = [by_date[d] for d in sorted(by_date.keys())]
    return out


def _resolve_explicit_bars(
    sym: str,
    explicit_price_map: Mapping[str, List[Dict[str, Any]]],
) -> Optional[List[Dict[str, Any]]]:
    """Lookup ticker price series with dot/hyphen alias fallback (e.g. BRK.B <-> BRK-B)."""
    for key in (sym, sym.replace(".", "-"), sym.replace("-", ".")):
        bars = explicit_price_map.get(key)
        if bars:
            return bars
    return None


def _extract_observed_sparse_prices(
    snapshot: Mapping[str, Any],
    snapshot_trade_date: Optional[date],
) -> Tuple[Dict[str, Dict[date, Dict[str, Any]]], List[date]]:
    """Extract sparse observed closing prices from snapshot itself (zero fabrication)."""
    obs: Dict[str, Dict[date, Dict[str, Any]]] = defaultdict(dict)
    calendar_dates: set[date] = set()
    if snapshot_trade_date is not None:
        calendar_dates.add(snapshot_trade_date)

    sh = snapshot.get("signalHistory")
    if isinstance(sh, list):
        for item in sh:
            if not isinstance(item, Mapping):
                continue
            sym = str(item.get("ticker") or "").strip().upper()
            dt = parse_iso_date(item.get("tradeDate"))
            if dt is not None:
                calendar_dates.add(dt)
            if not sym:
                continue
            entry_c = _to_positive_float(item.get("entryClose"))
            if dt is not None and entry_c is not None:
                obs[sym][dt] = {"date": dt, "close": entry_c, "high": None, "low": None}
            latest_c = _to_positive_float(item.get("latestClose"))
            if snapshot_trade_date is not None and latest_c is not None:
                days_held = _to_nonneg_int(item.get("daysHeld"))
                ret_pct = _to_finite_float(item.get("returnPct"))
                is_suspect_fallback = (
                    dt is not None
                    and snapshot_trade_date > dt
                    and entry_c is not None
                    and abs(latest_c - entry_c) < 1e-9
                    and ret_pct == 0.0
                    and (days_held or 0) > 0
                )
                if not is_suspect_fallback:
                    obs[sym].setdefault(
                        snapshot_trade_date,
                        {"date": snapshot_trade_date, "close": latest_c, "high": None, "low": None},
                    )

    tickers = snapshot.get("tickers")
    if isinstance(tickers, Mapping) and snapshot_trade_date is not None:
        for sym_raw, prof in tickers.items():
            if not isinstance(prof, Mapping):
                continue
            sym = str(prof.get("ticker") or sym_raw or "").strip().upper()
            c = _to_positive_float(prof.get("close"))
            if sym and c is not None:
                obs[sym][snapshot_trade_date] = {
                    "date": snapshot_trade_date,
                    "close": c,
                    "high": None,
                    "low": None,
                }

    for rkey in ("radar1", "radar2", "radar3", "putRadar"):
        arr = snapshot.get(rkey)
        if isinstance(arr, list) and snapshot_trade_date is not None:
            for item in arr:
                if not isinstance(item, Mapping):
                    continue
                sym = str(item.get("ticker") or "").strip().upper()
                c = _to_positive_float(item.get("close"))
                if sym and c is not None:
                    obs[sym].setdefault(
                        snapshot_trade_date,
                        {"date": snapshot_trade_date, "close": c, "high": None, "low": None},
                    )

    return obs, sorted(calendar_dates)


def _lookup_horizon_price(
    sig_date: date,
    horizon: int,
    explicit_bars: Optional[Sequence[Mapping[str, Any]]],
    sparse_by_date: Optional[Mapping[date, Mapping[str, Any]]],
    calendar_dates: Sequence[date],
    calendar_index: Mapping[date, int],
) -> Tuple[Optional[float], Optional[date], str]:
    """Return (exit_close, exit_date, alignment_mode) for forward trading-day horizon."""
    if explicit_bars:
        future = [
            b
            for b in explicit_bars
            if b["date"] > sig_date and _to_positive_float(b.get("close")) is not None
        ]
        if len(future) >= horizon:
            target = future[horizon - 1]
            return float(target["close"]), target["date"], "explicit_price_series"
        return None, None, "insufficient_horizon"

    if sparse_by_date and sig_date in calendar_index:
        target_idx = calendar_index[sig_date] + horizon
        if 0 <= target_idx < len(calendar_dates):
            target_dt = calendar_dates[target_idx]
            bar = sparse_by_date.get(target_dt)
            if bar is not None and _to_positive_float(bar.get("close")) is not None:
                return float(bar["close"]), target_dt, "sparse_calendar_aligned"
            return None, target_dt, "missing_intermediate_price"
        return None, None, "insufficient_horizon"

    return None, None, "missing_price_series"


def _inspect_snapshot_schema(snapshot: Mapping[str, Any]) -> Dict[str, Any]:
    """Audit top-level structure and key field availability across the snapshot."""
    meta = snapshot.get("meta") if isinstance(snapshot.get("meta"), Mapping) else {}
    sh = snapshot.get("signalHistory") if isinstance(snapshot.get("signalHistory"), list) else []
    tickers = snapshot.get("tickers") if isinstance(snapshot.get("tickers"), Mapping) else {}

    radar_summary: Dict[str, Any] = {}
    for rkey in ("radar1", "radar2", "radar3", "putRadar"):
        arr = snapshot.get(rkey)
        valid_items = [x for x in arr if isinstance(x, Mapping)] if isinstance(arr, list) else []
        contract_keys: set[str] = set()
        item_keys: set[str] = set()
        for it in valid_items:
            item_keys.update(it.keys())
            c = it.get("contract")
            if isinstance(c, Mapping):
                contract_keys.update(c.keys())
        radar_summary[rkey] = {
            "count": len(valid_items),
            "itemKeys": sorted(item_keys),
            "contractKeys": sorted(contract_keys),
        }

    sh_keys: set[str] = set()
    for row in sh:
        if isinstance(row, Mapping):
            sh_keys.update(row.keys())

    ticker_keys: set[str] = set()
    has_ticker_price_series = False
    for prof in tickers.values():
        if isinstance(prof, Mapping):
            ticker_keys.update(prof.keys())
            if any(k in prof for k in ("priceHistory", "candles", "closes", "history")):
                has_ticker_price_series = True

    return {
        "topLevelKeys": sorted(snapshot.keys()),
        "meta": dict(meta),
        "signalHistoryCount": len(sh),
        "signalHistoryKeys": sorted(sh_keys),
        "tickersCount": len(tickers),
        "tickerKeys": sorted(ticker_keys),
        "hasEmbeddedPriceSeries": bool(
            isinstance(snapshot.get("priceHistory"), Mapping)
            or isinstance(snapshot.get("prices"), Mapping)
            or has_ticker_price_series
        ),
        "radars": radar_summary,
    }


def run_backtest(
    snapshot: Mapping[str, Any],
    external_prices: Optional[Mapping[str, Any]] = None,
    horizons: Sequence[int] = DEFAULT_HORIZONS,
) -> Dict[str, Any]:
    """Run full offline backtest & expectancy statistics on a US options snapshot."""
    safe_snapshot: Mapping[str, Any] = snapshot if isinstance(snapshot, Mapping) else {}
    clean_horizons = sorted({int(h) for h in horizons if isinstance(h, int) and h > 0}) or list(DEFAULT_HORIZONS)
    max_horizon = max(clean_horizons)

    schema_audit = _inspect_snapshot_schema(safe_snapshot)
    meta = safe_snapshot.get("meta") if isinstance(safe_snapshot.get("meta"), Mapping) else {}
    snapshot_trade_date = parse_iso_date(meta.get("tradeDate"))

    # Merge explicit price series from external_prices + optional embedded priceHistory/prices
    explicit_price_map: Dict[str, List[Dict[str, Any]]] = {}
    for candidate_src in (
        safe_snapshot.get("priceHistory"),
        safe_snapshot.get("prices"),
        external_prices,
    ):
        norm = normalize_price_series_map(candidate_src)
        for sym, bars in norm.items():
            if sym not in explicit_price_map:
                explicit_price_map[sym] = bars
            else:
                merged = {b["date"]: b for b in explicit_price_map[sym]}
                for b in bars:
                    merged[b["date"]] = b
                explicit_price_map[sym] = [merged[d] for d in sorted(merged.keys())]

    tickers_dict = safe_snapshot.get("tickers") if isinstance(safe_snapshot.get("tickers"), Mapping) else {}
    for sym_raw, prof in tickers_dict.items():
        if not isinstance(prof, Mapping):
            continue
        sym = str(prof.get("ticker") or sym_raw or "").strip().upper()
        for ph_key in ("priceHistory", "candles", "closes", "history"):
            if ph_key in prof and prof[ph_key]:
                norm = normalize_price_series_map({sym: prof[ph_key]})
                if sym in norm and sym not in explicit_price_map:
                    explicit_price_map[sym] = norm[sym]

    sparse_prices, inferred_calendar = _extract_observed_sparse_prices(safe_snapshot, snapshot_trade_date)

    all_cal_dates = set(inferred_calendar)
    for bars in explicit_price_map.values():
        for b in bars:
            all_cal_dates.add(b["date"])
    calendar_dates = sorted(all_cal_dates)
    calendar_index = {d: i for i, d in enumerate(calendar_dates)}

    raw_history = safe_snapshot.get("signalHistory")
    raw_history_list = raw_history if isinstance(raw_history, list) else []

    ticker_context: Dict[str, Mapping[str, Any]] = {}
    for sym_raw, prof in tickers_dict.items():
        if isinstance(prof, Mapping):
            sym = str(prof.get("ticker") or sym_raw or "").strip().upper()
            if sym:
                ticker_context[sym] = prof

    evaluated_signals: List[Dict[str, Any]] = []
    skipped_invalid_rows = 0
    missing_entry_price_count = 0
    iv_hv_present = 0
    call_flow_present = 0
    explicit_direction_present = 0
    explicit_side_present = 0
    unique_signal_dates: set[str] = set()

    for raw in raw_history_list:
        if not isinstance(raw, Mapping):
            skipped_invalid_rows += 1
            continue
        sym = str(raw.get("ticker") or "").strip().upper()
        sig_dt = parse_iso_date(raw.get("tradeDate"))
        source = str(raw.get("source") or "未分類訊號").strip() or "未分類訊號"
        if not sym or sig_dt is None:
            skipped_invalid_rows += 1
            continue

        unique_signal_dates.add(sig_dt.isoformat())
        direction, side, dir_basis = infer_direction_and_side(raw)
        if dir_basis == "explicit":
            explicit_direction_present += 1
            if raw.get("side") is not None:
                explicit_side_present += 1

        entry_close = _to_positive_float(raw.get("entryClose"))
        explicit_bars = _resolve_explicit_bars(sym, explicit_price_map)
        if entry_close is None and explicit_bars:
            for b in explicit_bars:
                if b["date"] == sig_dt and _to_positive_float(b.get("close")) is not None:
                    entry_close = float(b["close"])
                    break
        if entry_close is None:
            missing_entry_price_count += 1

        iv_hv = _to_positive_float(raw.get("ivHvRatio"))
        call_flow = _to_finite_float(raw.get("callFlowPct"))
        if call_flow is not None and not (0.0 <= call_flow <= 100.0):
            call_flow = None
        if snapshot_trade_date is not None and sig_dt == snapshot_trade_date and sym in ticker_context:
            prof = ticker_context[sym]
            if iv_hv is None:
                iv_hv = _to_positive_float(prof.get("ivHvRatio"))
            if call_flow is None:
                cf_cand = _to_finite_float(prof.get("callFlowPct"))
                if cf_cand is not None and 0.0 <= cf_cand <= 100.0:
                    call_flow = cf_cand
        if iv_hv is not None:
            iv_hv_present += 1
        if call_flow is not None:
            call_flow_present += 1

        iv_hv_bucket = classify_iv_hv_bucket(iv_hv)
        call_flow_bucket = classify_call_flow_bucket(call_flow)

        # Forward horizon returns (1D, 3D, 5D)
        horizon_results: Dict[str, Dict[str, Any]] = {}
        sparse_sym = sparse_prices.get(sym)
        for h in clean_horizons:
            h_key = f"{h}D"
            if entry_close is None:
                horizon_results[h_key] = {
                    "returnPct": None,
                    "exitClose": None,
                    "exitDate": None,
                    "status": "missing_entry_price",
                }
                continue
            exit_px, exit_dt, mode = _lookup_horizon_price(
                sig_date=sig_dt,
                horizon=h,
                explicit_bars=explicit_bars,
                sparse_by_date=sparse_sym,
                calendar_dates=calendar_dates,
                calendar_index=calendar_index,
            )
            ret = compute_directional_return_pct(entry_close, exit_px, direction) if exit_px is not None else None
            horizon_results[h_key] = {
                "returnPct": _round_or_none(ret, 4),
                "exitClose": _round_or_none(exit_px, 4),
                "exitDate": exit_dt.isoformat() if exit_dt else None,
                "status": mode,
            }

        # Realized mark-to-market return from signalHistory (daysHeld > 0)
        days_held = _to_nonneg_int(raw.get("daysHeld"))
        if days_held is None and snapshot_trade_date is not None:
            days_held = max(0, (snapshot_trade_date - sig_dt).days)
        latest_close = _to_positive_float(raw.get("latestClose"))
        if latest_close is None and explicit_bars:
            # Fallback to latest bar after sig_dt from explicit price series
            future_all = [b for b in explicit_bars if b["date"] > sig_dt and _to_positive_float(b.get("close")) is not None]
            if future_all:
                latest_close = float(future_all[-1]["close"])
                if days_held is None or days_held == 0:
                    days_held = max(1, (future_all[-1]["date"] - sig_dt).days)

        realized_ret: Optional[float] = None
        realized_status = "same_day_open"
        if entry_close is None:
            realized_status = "missing_entry_price"
        elif days_held is not None and days_held > 0:
            if latest_close is not None:
                realized_ret = compute_directional_return_pct(entry_close, latest_close, direction)
                realized_status = "realized_latest_close"
            else:
                raw_ret = _to_finite_float(raw.get("returnPct"))
                if raw_ret is not None:
                    # Explicit direction/side records from update_signal_history already store directional returnPct
                    realized_ret = raw_ret if dir_basis == "explicit" else (-raw_ret if direction == "SHORT" else raw_ret)
                    realized_status = "realized_return_field"
                else:
                    realized_status = "missing_latest_price"

        # MFE / MAE over post-entry window up to max_horizon
        mfe_pct: Optional[float] = None
        mae_pct: Optional[float] = None
        mfe_basis = "unavailable"
        if entry_close is not None:
            if explicit_bars:
                future_window = [b for b in explicit_bars if b["date"] > sig_dt][:max_horizon]
                mfe_pct, mae_pct, mfe_basis = compute_mfe_mae_for_path(entry_close, future_window, direction)
            elif sparse_sym and sig_dt in calendar_index:
                s_idx = calendar_index[sig_dt]
                window_dates = set(calendar_dates[s_idx + 1 : s_idx + 1 + max_horizon])
                pts = [sparse_sym[d] for d in sorted(window_dates) if d in sparse_sym]
                if len(pts) >= 2:
                    mfe_pct, mae_pct, _ = compute_mfe_mae_for_path(entry_close, pts, direction)
                    mfe_basis = "sparse_observed_path"

        evaluated_signals.append(
            {
                "tradeDate": sig_dt.isoformat(),
                "ticker": sym,
                "source": source,
                "direction": direction,
                "side": side,
                "directionBasis": dir_basis,
                "entryClose": _round_or_none(entry_close, 4),
                "latestClose": _round_or_none(latest_close, 4),
                "daysHeld": days_held,
                "ivHvRatio": _round_or_none(iv_hv, 4),
                "ivHvBucket": iv_hv_bucket,
                "callFlowPct": _round_or_none(call_flow, 2),
                "callFlowBucket": call_flow_bucket,
                "horizons": horizon_results,
                "realizedReturnPct": _round_or_none(realized_ret, 4),
                "realizedStatus": realized_status,
                "mfePct": mfe_pct,
                "maePct": mae_pct,
                "mfeMaeBasis": mfe_basis,
            }
        )

    def _summarize_group(name: str, items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        h_stats: Dict[str, Any] = {}
        for h in clean_horizons:
            h_key = f"{h}D"
            rets = [
                x["horizons"][h_key]["returnPct"]
                for x in items
                if x["horizons"][h_key]["returnPct"] is not None
            ]
            statuses = defaultdict(int)
            for x in items:
                statuses[x["horizons"][h_key]["status"]] += 1
            stats = compute_return_metrics(rets)
            stats["statusBreakdown"] = dict(sorted(statuses.items()))
            h_stats[h_key] = stats

        realized_rets = [x["realizedReturnPct"] for x in items if x["realizedReturnPct"] is not None]
        realized_stats = compute_return_metrics(realized_rets)
        same_day_count = sum(1 for x in items if x["realizedStatus"] == "same_day_open")
        realized_stats["sameDayOpenCount"] = same_day_count

        mfe_vals = [x["mfePct"] for x in items if x["mfePct"] is not None]
        mae_vals = [x["maePct"] for x in items if x["maePct"] is not None]
        mfe_bases = [x["mfeMaeBasis"] for x in items if x["mfePct"] is not None]
        mfe_mae = summarize_mfe_mae(mfe_vals, mae_vals, mfe_bases)

        return {
            "source": name,
            "totalSignals": len(items),
            "uniqueTickers": len({x["ticker"] for x in items}),
            "uniqueTradeDates": len({x["tradeDate"] for x in items}),
            "longCount": sum(1 for x in items if x["direction"] == "LONG"),
            "shortCount": sum(1 for x in items if x["direction"] == "SHORT"),
            "callCount": sum(1 for x in items if x["side"] == "CALL"),
            "putCount": sum(1 for x in items if x["side"] == "PUT"),
            "horizons": h_stats,
            "realizedLatest": realized_stats,
            "mfeMae": mfe_mae,
        }

    # Group by radar source
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for sig in evaluated_signals:
        grouped[sig["source"]].append(sig)

    preferred_order = ["雷達一·五維共振", "雷達二·機構大單", "雷達三·小資OTM", "看跌異動雷達"]
    ordered_sources = [s for s in preferred_order if s in grouped] + sorted(
        s for s in grouped.keys() if s not in preferred_order
    )
    by_source: Dict[str, Any] = {src: _summarize_group(src, grouped[src]) for src in ordered_sources}

    # Stratified breakdowns: CALL vs PUT, IV/HV regime, callFlowPct regime
    by_side_items: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_iv_items: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    by_cf_items: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for sig in evaluated_signals:
        by_side_items[sig["side"]].append(sig)
        by_iv_items[sig["ivHvBucket"]].append(sig)
        by_cf_items[sig["callFlowBucket"]].append(sig)

    stratified = {
        "bySide": {s: _summarize_group(s, by_side_items.get(s, [])) for s in SIDE_ORDER},
        "byIvHvBucket": {b: _summarize_group(b, by_iv_items.get(b, [])) for b in IV_HV_BUCKETS_ORDER},
        "byCallFlowBucket": {b: _summarize_group(b, by_cf_items.get(b, [])) for b in CALL_FLOW_BUCKETS_ORDER},
    }

    put_radar_current = schema_audit["radars"]["putRadar"]["count"]
    put_history_count = sum(1 for x in evaluated_signals if x["side"] == "PUT")
    overall = _summarize_group("ALL", evaluated_signals)

    # Objective blind spot detection
    blind_spots: List[str] = []
    total_valid = len(evaluated_signals)
    if total_valid == 0:
        blind_spots.append("signalHistory 為空或無有效訊號列，無法計算任何歷史統計。")
    else:
        if len(unique_signal_dates) < 20:
            blind_spots.append(
                f"歷史交易日僅覆蓋 {len(unique_signal_dates)} 天（{min(unique_signal_dates)} 至 {max(unique_signal_dates)}），"
                "統計代表性偏弱（screener.py 預設保留上限已上調至 30 個交易日，將於後續每日掃描逐步累積）。"
            )
        for src, g in by_source.items():
            if g["totalSignals"] < MIN_STAT_SAMPLE_WARN:
                blind_spots.append(
                    f"「{src}」總樣本僅 {g['totalSignals']} 筆（低於 {MIN_STAT_SAMPLE_WARN} 筆門檻），勝率與期望值波動極大。"
                )
        if not explicit_price_map:
            blind_spots.append(
                "輸入快照不含每日 OHLC／收市價序列（priceHistory 缺失）："
                "1D / 3D / 5D 僅能對齊快照內自然重合嘅交易日收市價，大部分歷史訊號缺中間日收市價；"
                "MFE / MAE 亦無法覆蓋僅有單點 latestClose 嘅訊號（可透過 --prices-json 傳入日線序列補齊）。"
            )
        if put_radar_current > 0 and put_history_count == 0:
            blind_spots.append(
                f"當前快照 putRadar 有 {put_radar_current} 筆看跌大單，但既有歷史檔內 PUT 訊號仍為 0 筆"
                "（screener.py 已補寫 putRadar 進 signalHistory，將於下次掃描起開始累積）。"
            )
        if iv_hv_present < total_valid:
            blind_spots.append(
                f"signalHistory 內僅 {iv_hv_present}/{total_valid} 筆有 ivHvRatio（既有舊歷史未持久化，新掃描將自動補寫）。"
            )
        if call_flow_present < total_valid:
            blind_spots.append(
                f"signalHistory 內僅 {call_flow_present}/{total_valid} 筆有 callFlowPct（既有舊歷史未持久化，新掃描將自動補寫）。"
            )
        if explicit_direction_present < total_valid:
            blind_spots.append(
                f"signalHistory 內 {explicit_direction_present}/{total_valid} 筆含顯式 direction/side（其餘舊記錄由 source/detail 推斷）。"
            )
        if missing_entry_price_count > 0:
            blind_spots.append(f"有 {missing_entry_price_count} 筆訊號缺少有效 entryClose，已自動跳過報酬計算。")
        blind_spots.append(
            "現有報酬以正股收市價（entryClose → 後續收市價）衡量，未反映期權合約實盤權利金、買賣價差、Theta 衰減與財報 IV Crush。"
        )

    report = {
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "snapshotMeta": dict(meta),
        "schemaAudit": schema_audit,
        "config": {
            "horizons": clean_horizons,
            "hasExternalOrEmbeddedPriceSeries": bool(explicit_price_map),
            "priceSeriesTickerCount": len(explicit_price_map),
            "calendarDateCount": len(calendar_dates),
            "calendarRange": (
                [calendar_dates[0].isoformat(), calendar_dates[-1].isoformat()]
                if calendar_dates
                else []
            ),
        },
        "summary": {
            "rawSignalHistoryRows": len(raw_history_list),
            "validSignals": total_valid,
            "skippedInvalidRows": skipped_invalid_rows,
            "missingEntryPriceCount": missing_entry_price_count,
            "uniqueTradeDates": len(unique_signal_dates),
            "uniqueTickers": len({x["ticker"] for x in evaluated_signals}),
            "ivHvCoverage": f"{iv_hv_present}/{total_valid}",
            "callFlowCoverage": f"{call_flow_present}/{total_valid}",
            "explicitDirectionCoverage": f"{explicit_direction_present}/{total_valid}",
            "explicitSideCoverage": f"{explicit_side_present}/{total_valid}",
            "currentPutRadarCount": put_radar_current,
            "putRadarHistoryCount": put_history_count,
        },
        "overall": overall,
        "bySource": by_source,
        "stratified": stratified,
        "blindSpots": blind_spots,
        "signals": evaluated_signals,
    }
    return _sanitize_json(report)


def _fmt_pct(val: Optional[float], signed: bool = True) -> str:
    if val is None:
        return "--"
    if signed:
        return f"{val:+.2f}%"
    return f"{val:.2f}%"


def _fmt_num(val: Optional[float], digits: int = 2) -> str:
    if val is None:
        return "--"
    return f"{val:.{digits}f}"


def _append_group_rows(
    lines: List[str],
    label: str,
    grp: Mapping[str, Any],
    horizons: Sequence[int],
    compact_horizons: bool = False,
) -> None:
    total_n = grp.get("totalSignals", 0)
    if compact_horizons:
        h1 = (grp.get("horizons") or {}).get("1D") or {}
        h3 = (grp.get("horizons") or {}).get("3D") or {}
        h5 = (grp.get("horizons") or {}).get("5D") or {}
        rl = grp.get("realizedLatest") or {}
        lines.append(
            f"| {label} | {total_n} | "
            f"{h1.get('sampleCount', 0)} ({_fmt_pct(h1.get('expectancyPct'))}) | "
            f"{h3.get('sampleCount', 0)} ({_fmt_pct(h3.get('expectancyPct'))}) | "
            f"{h5.get('sampleCount', 0)} ({_fmt_pct(h5.get('expectancyPct'))}) | "
            f"{rl.get('sampleCount', 0)} | {_fmt_pct(rl.get('winRatePct'), signed=False)} | "
            f"{_fmt_num(rl.get('avgWinLossRatio'))} | {_fmt_pct(rl.get('expectancyPct'))} |"
        )
        return

    for h in horizons:
        h_key = f"{h}D"
        st = (grp.get("horizons") or {}).get(h_key) or {}
        rng = (
            f"[{_fmt_pct(st.get('minReturnPct'))}, {_fmt_pct(st.get('maxReturnPct'))}]"
            if st.get("sampleCount", 0) > 0
            else "--"
        )
        lines.append(
            f"| {label} | {total_n} | {h_key} | {st.get('sampleCount', 0)} | "
            f"{_fmt_pct(st.get('winRatePct'), signed=False)} | {_fmt_pct(st.get('avgWinPct'))} | "
            f"{_fmt_pct(-st['avgLossPct']) if st.get('avgLossPct') is not None else '--'} | "
            f"{_fmt_num(st.get('avgWinLossRatio'))} | {_fmt_pct(st.get('expectancyPct'))} | "
            f"{_fmt_pct(st.get('medianReturnPct'))} | {rng} |"
        )
    rl = grp.get("realizedLatest") or {}
    rng = (
        f"[{_fmt_pct(rl.get('minReturnPct'))}, {_fmt_pct(rl.get('maxReturnPct'))}]"
        if rl.get("sampleCount", 0) > 0
        else "--"
    )
    lines.append(
        f"| {label} | {total_n} | 最新(daysHeld>0) | {rl.get('sampleCount', 0)} | "
        f"{_fmt_pct(rl.get('winRatePct'), signed=False)} | {_fmt_pct(rl.get('avgWinPct'))} | "
        f"{_fmt_pct(-rl['avgLossPct']) if rl.get('avgLossPct') is not None else '--'} | "
        f"{_fmt_num(rl.get('avgWinLossRatio'))} | {_fmt_pct(rl.get('expectancyPct'))} | "
        f"{_fmt_pct(rl.get('medianReturnPct'))} | {rng} |"
    )


def render_markdown_report(report: Mapping[str, Any]) -> str:
    """Render a concise human-readable Markdown summary report."""
    meta = report.get("snapshotMeta") or {}
    summary = report.get("summary") or {}
    cfg = report.get("config") or {}
    horizons = cfg.get("horizons") or [1, 3, 5]

    lines: List[str] = [
        "# 美股期權訊號歷史回測與期望值統計（Offline v2）",
        "",
        f"- **快照交易日**：`{meta.get('tradeDate', '--')}`（產生時間：`{meta.get('generatedAtHKT', '--')}`）",
        f"- **有效歷史訊號**：`{summary.get('validSignals', 0)}` 筆（原始 `{summary.get('rawSignalHistoryRows', 0)}` 筆，涵蓋 `{summary.get('uniqueTradeDates', 0)}` 個交易日、`{summary.get('uniqueTickers', 0)}` 隻標的）",
        f"- **價格序列來源**：{'外部/內嵌每日序列（' + str(cfg.get('priceSeriesTickerCount', 0)) + ' 隻）' if cfg.get('hasExternalOrEmbeddedPriceSeries') else '僅快照內稀疏觀測收市價（無完整日線序列）'}",
        f"- **背景欄位覆蓋**：顯式方向 `{summary.get('explicitDirectionCoverage', '0/0')}`｜IV/HV `{summary.get('ivHvCoverage', '0/0')}`｜callFlowPct `{summary.get('callFlowCoverage', '0/0')}`｜PUT 歷史 `{summary.get('putRadarHistoryCount', 0)}` 筆（當日 putRadar `{summary.get('currentPutRadarCount', 0)}` 筆）",
        "",
        "## 各雷達分組統計（1D / 3D / 5D 前瞻與最新已實現）",
        "",
        "| 雷達／訊號來源 | 總樣本 | 區間 | 有效數 | 勝率 | 平均賺 | 平均虧 | 平均賺虧比 | 期望值 | 中位數 | 區間 [Min, Max] |",
        "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]

    groups: List[Tuple[str, Mapping[str, Any]]] = []
    by_source = report.get("bySource") or {}
    for src, grp in by_source.items():
        groups.append((src, grp))
    if report.get("overall"):
        groups.append(("**ALL（全部合併）**", report["overall"]))

    for label, grp in groups:
        _append_group_rows(lines, label, grp, horizons, compact_horizons=False)

    stratified = report.get("stratified") or {}
    for title, key in (
        ("## 分層統計：CALL vs PUT（方向分組）", "bySide"),
        ("## 分層統計：IV/HV 估值分組", "byIvHvBucket"),
        ("## 分層統計：機構 Call 資金流分組", "byCallFlowBucket"),
    ):
        bucket_map = stratified.get(key) or {}
        if not bucket_map:
            continue
        lines.extend(
            [
                "",
                title,
                "",
                "| 分組 | 總樣本 | 1D 樣本(期望值) | 3D 樣本(期望值) | 5D 樣本(期望值) | 最新有效數 | 最新勝率 | 最新賺虧比 | 最新期望值 |",
                "|---|---:|---|---|---|---:|---:|---:|---:|",
            ]
        )
        for b_label, b_grp in bucket_map.items():
            _append_group_rows(lines, b_label, b_grp, horizons, compact_horizons=True)

    lines.extend(
        [
            "",
            "## MFE / MAE（持有路徑最大有利／不利波動）",
            "",
            "| 雷達／訊號來源 | 可計算筆數 | 依據 | 平均 MFE | 中位 MFE | 最大 MFE | 平均 MAE | 中位 MAE | 最差 MAE |",
            "|---|---:|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for label, grp in groups:
        mm = grp.get("mfeMae") or {}
        lines.append(
            f"| {label} | {mm.get('sampleCount', 0)} | {mm.get('basis', 'unavailable')} | "
            f"{_fmt_pct(mm.get('avgMfePct'))} | {_fmt_pct(mm.get('medianMfePct'))} | {_fmt_pct(mm.get('maxMfePct'))} | "
            f"{_fmt_pct(mm.get('avgMaePct'))} | {_fmt_pct(mm.get('medianMaePct'))} | {_fmt_pct(mm.get('worstMaePct'))} |"
        )

    blind_spots = report.get("blindSpots") or []
    lines.extend(["", "## 數據盲點與限制", ""])
    if blind_spots:
        for b in blind_spots:
            lines.append(f"- {b}")
    else:
        lines.append("- 未檢出明顯數據盲點。")
    lines.append("")
    return "\n".join(lines)


def _safe_load_json(path: Path) -> Tuple[Optional[Any], Optional[str]]:
    if not path.exists():
        return None, f"檔案不存在：{path}"
    try:
        text = path.read_text(encoding="utf-8")
        return json.loads(text), None
    except Exception as exc:
        return None, f"讀取或解析 JSON 失敗（{path}）：{exc}"


def _parse_horizons_arg(raw: str) -> List[int]:
    out: List[int] = []
    for part in str(raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            val = int(part)
            if val > 0:
                out.append(val)
        except ValueError:
            continue
    return sorted(set(out)) or list(DEFAULT_HORIZONS)


def _guard_output_dir(output_dir: Path, repo_root: Path) -> Path:
    resolved = output_dir.resolve()
    docs_root = (repo_root / "docs").resolve()
    if resolved == docs_root or docs_root in resolved.parents:
        raise ValueError(f"安全防護：拒絕輸出至 GitHub Pages 目錄 ({resolved})，請改用本機 artifacts/ 目錄。")
    return resolved


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline backtest & expectancy statistics for US options signals."
    )
    parser.add_argument(
        "--input",
        default="docs/data/us_options_data.json",
        help="Path to us_options_data.json snapshot (read-only).",
    )
    parser.add_argument(
        "--prices-json",
        default=None,
        help="Optional offline daily price series JSON for full 1D/3D/5D and MFE/MAE alignment.",
    )
    parser.add_argument(
        "--output-dir",
        default="artifacts",
        help="Directory for JSON/Markdown output summaries (default: artifacts).",
    )
    parser.add_argument(
        "--horizons",
        default="1,3,5",
        help="Comma-separated forward trading-day horizons (default: 1,3,5).",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    input_path = Path(args.input)
    if not input_path.is_absolute():
        input_path = (Path.cwd() / input_path).resolve()
        if not input_path.exists():
            alt = (repo_root / args.input).resolve()
            if alt.exists():
                input_path = alt

    snapshot, err = _safe_load_json(input_path)
    if err or not isinstance(snapshot, Mapping):
        print(f"[WARN] {err or '輸入 JSON 非物件結構'}，以空快照安全容錯輸出。", file=sys.stderr)
        snapshot = {}

    external_prices: Optional[Mapping[str, Any]] = None
    if args.prices_json:
        p_path = Path(args.prices_json)
        if not p_path.is_absolute():
            p_path = (Path.cwd() / p_path).resolve()
            if not p_path.exists():
                alt_p = (repo_root / args.prices_json).resolve()
                if alt_p.exists():
                    p_path = alt_p
        loaded_prices, p_err = _safe_load_json(p_path)
        if p_err or not isinstance(loaded_prices, Mapping):
            print(f"[WARN] {p_err or '價格序列 JSON 非物件結構'}，忽略外部價格序列繼續執行。", file=sys.stderr)
        else:
            external_prices = loaded_prices

    horizons = _parse_horizons_arg(args.horizons)
    report = run_backtest(snapshot, external_prices=external_prices, horizons=horizons)
    md_text = render_markdown_report(report)

    out_dir_raw = Path(args.output_dir)
    if not out_dir_raw.is_absolute():
        out_dir_raw = repo_root / out_dir_raw
    out_dir = _guard_output_dir(out_dir_raw, repo_root)
    out_dir.mkdir(parents=True, exist_ok=True)

    json_out = out_dir / "us_options_signal_backtest.json"
    md_out = out_dir / "us_options_signal_backtest.md"
    json_out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    md_out.write_text(md_text, encoding="utf-8")

    print(md_text)
    print(f"[OK] JSON written: {json_out}")
    print(f"[OK] Markdown written: {md_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
