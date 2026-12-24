"""Pure-Python quantitative analytics for AutoStockScreener (stdlib only, 100% unit-testable).

Covers:
1. Options microstructure quality (mid price, bid-ask spread %, active buy/sell lean).
2. IV vs HV20 valuation & strategy hint (long option vs vertical spread).
3. Earnings IV Crush detection (expiry crossing next earnings date).
4. Options OI structure: Call Wall, Put Wall, and Max Pain.
5. Technical risk metrics: HV20/HV60, ATR14 stop-loss, candle close strength, EMA50 extension.
6. Market regime (BULL / NEUTRAL / BEAR) & 63-day Relative Strength (RS).
7. Causal 2-year Walk-Forward backtest of the 5-Dimension Volume-Price Resonance strategy.
8. Rolling 15-day signal performance tracker & holiday anti-duplicate check.
"""

from __future__ import annotations

from datetime import date, datetime
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple


# ---------------------------------------------------------------------------
# 1. Options Quote Quality & Microstructure
# ---------------------------------------------------------------------------
def evaluate_option_quote(
    bid: Optional[float],
    ask: Optional[float],
    last_price: Optional[float],
) -> Dict[str, Any]:
    """Evaluate option mid-price, bid-ask spread %, liquidity tier, and buy/sell lean."""
    b = float(bid) if (bid is not None and math.isfinite(bid) and bid > 0) else 0.0
    a = float(ask) if (ask is not None and math.isfinite(ask) and ask > 0) else 0.0
    lp = float(last_price) if (last_price is not None and math.isfinite(last_price) and last_price > 0) else 0.0

    has_two_sided = b > 0.0 and a >= b and a > 0.0
    if has_two_sided:
        mid = round((b + a) / 2.0, 4)
        spread_pct = round(((a - b) / mid) * 100.0, 1) if mid > 0 else None
    else:
        mid = round(lp if lp > 0 else a, 4)
        spread_pct = None

    if spread_pct is None:
        liquidity = "UNKNOWN"
    elif spread_pct <= 8.0:
        liquidity = "TIGHT"
    elif spread_pct <= 15.0:
        liquidity = "NORMAL"
    else:
        liquidity = "WIDE"

    # Estimate whether the last print leaned toward ask (aggressive buy) or bid (sell/write)
    side_bias = "NEUTRAL"
    side_bias_zh = "中性成交"
    if has_two_sided and lp > 0 and (a - b) > 1e-6:
        pos = (lp - b) / (a - b)
        if pos >= 0.70:
            side_bias = "BUY_LEAN"
            side_bias_zh = "貼近賣價（偏主動買盤）"
        elif pos <= 0.30:
            side_bias = "SELL_LEAN"
            side_bias_zh = "貼近買價（慎防賣方收租）"

    # Effective mark price: prefer mid when two-sided quote is reasonable, else lastPrice
    effective_price = mid if (has_two_sided and (spread_pct is not None and spread_pct <= 35.0)) else (lp if lp > 0 else mid)
    return {
        "bid": round(b, 2) if b > 0 else None,
        "ask": round(a, 2) if a > 0 else None,
        "midPrice": round(mid, 2) if mid > 0 else None,
        "effectivePrice": round(effective_price, 2) if effective_price > 0 else 0.0,
        "spreadPct": spread_pct,
        "liquidity": liquidity,
        "sideBias": side_bias,
        "sideBiasZh": side_bias_zh,
    }


# ---------------------------------------------------------------------------
# 2. IV vs HV Assessment
# ---------------------------------------------------------------------------
def compute_iv_hv_assessment(
    iv_pct: Optional[float],
    hv20_pct: Optional[float],
) -> Dict[str, Any]:
    """Compare option Implied Volatility against 20-day realized Historical Volatility."""
    if (
        iv_pct is None
        or hv20_pct is None
        or not math.isfinite(iv_pct)
        or not math.isfinite(hv20_pct)
        or iv_pct <= 0
        or hv20_pct <= 1.0
    ):
        return {
            "ivHvRatio": None,
            "ivVerdict": "UNKNOWN",
            "ivVerdictZh": "波幅數據不足",
            "strategyHint": "建議對照正股波動度評估權利金成本",
        }

    ratio = round(iv_pct / hv20_pct, 2)
    if ratio < 1.10:
        return {
            "ivHvRatio": ratio,
            "ivVerdict": "CHEAP",
            "ivVerdictZh": "🟢 期權抵買",
            "strategyHint": "IV 貼近或低於歷史波幅，適合直接單腿買入（Long Call/Put）",
        }
    if ratio <= 1.40:
        return {
            "ivHvRatio": ratio,
            "ivVerdict": "FAIR",
            "ivVerdictZh": "🟡 溢價合理",
            "strategyHint": "波幅定價合理，可單買或配搭輕微價外價差控制成本",
        }
    return {
        "ivHvRatio": ratio,
        "ivVerdict": "EXPENSIVE",
        "ivVerdictZh": "🔴 溢價偏貴",
        "strategyHint": "IV 顯著高於歷史波幅，慎防波幅回落；建議改用垂直價差（Bull Call / Bear Put Spread）",
    }


# ---------------------------------------------------------------------------
# 3. Earnings IV Crush Check
# ---------------------------------------------------------------------------
def _parse_iso_date(val: Any) -> Optional[date]:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def check_earnings_crush_risk(
    expiry_str: Optional[str],
    earnings_date_str: Optional[str],
    ref_date: date,
) -> Dict[str, Any]:
    """Flag contracts whose expiry crosses an upcoming earnings announcement (IV Crush risk)."""
    earn_dt = _parse_iso_date(earnings_date_str)
    exp_dt = _parse_iso_date(expiry_str)

    if earn_dt is None:
        return {
            "earningsDate": None,
            "daysToEarnings": None,
            "crossesEarnings": False,
            "earningsWarning": None,
        }

    days_to_earn = (earn_dt - ref_date).days
    if days_to_earn < 0:
        return {
            "earningsDate": None,
            "daysToEarnings": None,
            "crossesEarnings": False,
            "earningsWarning": None,
        }

    crosses = exp_dt is not None and (0 <= days_to_earn) and (earn_dt <= exp_dt)
    warn = (
        f"⚠️ 跨財報日（{earn_dt.isoformat()}，尚餘 {days_to_earn} 天），慎防業績後 IV Crush！"
        if crosses
        else None
    )
    return {
        "earningsDate": earn_dt.isoformat(),
        "daysToEarnings": days_to_earn,
        "crossesEarnings": crosses,
        "earningsWarning": warn,
    }


# ---------------------------------------------------------------------------
# 4. Call Wall, Put Wall & Max Pain
# ---------------------------------------------------------------------------
def compute_options_walls_and_max_pain(
    call_oi_by_strike: Mapping[float, float],
    put_oi_by_strike: Mapping[float, float],
    spot_price: float,
) -> Dict[str, Any]:
    """Compute Call Wall (resistance), Put Wall (support), and Max Pain from aggregated OI."""
    if spot_price <= 0:
        return {
            "callWall": None,
            "callWallOi": 0,
            "putWall": None,
            "putWallOi": 0,
            "maxPain": None,
        }

    # Restrict to realistic strikes around spot [0.70x, 1.35x] to ignore stale LEAPS/split noise
    lo, hi = spot_price * 0.70, spot_price * 1.35
    c_oi = {float(k): float(v) for k, v in call_oi_by_strike.items() if lo <= float(k) <= hi and float(v) > 0}
    p_oi = {float(k): float(v) for k, v in put_oi_by_strike.items() if lo <= float(k) <= hi and float(v) > 0}

    # Call Wall: highest Call OI at or above 98% of spot (overhead resistance)
    call_candidates = {k: v for k, v in c_oi.items() if k >= spot_price * 0.98} or c_oi
    call_wall, call_wall_oi = (
        max(call_candidates.items(), key=lambda kv: (kv[1], -abs(kv[0] - spot_price)))
        if call_candidates
        else (None, 0.0)
    )

    # Put Wall: highest Put OI at or below 102% of spot (downside support)
    put_candidates = {k: v for k, v in p_oi.items() if k <= spot_price * 1.02} or p_oi
    put_wall, put_wall_oi = (
        max(put_candidates.items(), key=lambda kv: (kv[1], -abs(kv[0] - spot_price)))
        if put_candidates
        else (None, 0.0)
    )

    # Max Pain: strike S minimizing total option buyer payout at expiry
    all_strikes = sorted(set(c_oi.keys()) | set(p_oi.keys()))
    max_pain = None
    if len(all_strikes) >= 3:
        best_pain = float("inf")
        for s_cand in all_strikes:
            pain = 0.0
            for k, oi in c_oi.items():
                if s_cand > k:
                    pain += (s_cand - k) * oi
            for k, oi in p_oi.items():
                if k > s_cand:
                    pain += (k - s_cand) * oi
            if pain < best_pain:
                best_pain = pain
                max_pain = s_cand

    return {
        "callWall": round(call_wall, 2) if call_wall is not None else None,
        "callWallOi": int(round(call_wall_oi)),
        "putWall": round(put_wall, 2) if put_wall is not None else None,
        "putWallOi": int(round(put_wall_oi)),
        "maxPain": round(max_pain, 2) if max_pain is not None else None,
    }


# ---------------------------------------------------------------------------
# 5. Technical Metrics: HV20/HV60, ATR14, Close Strength, EMA50 Extension
# ---------------------------------------------------------------------------
def _realized_vol_pct(closes: Sequence[float], window: int) -> Optional[float]:
    if len(closes) < window + 1:
        return None
    slice_c = closes[-(window + 1) :]
    log_rets: List[float] = []
    for i in range(1, len(slice_c)):
        prev, cur = float(slice_c[i - 1]), float(slice_c[i])
        if prev <= 0 or cur <= 0:
            return None
        log_rets.append(math.log(cur / prev))
    if len(log_rets) < 2:
        return None
    mean_r = sum(log_rets) / len(log_rets)
    var = sum((r - mean_r) ** 2 for r in log_rets) / (len(log_rets) - 1)
    return round(math.sqrt(var * 252.0) * 100.0, 1)


def compute_hv_and_atr(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    hv_window: int = 20,
    atr_window: int = 14,
) -> Dict[str, Optional[float]]:
    """Compute annualized HV20, HV60, ATR14, ATR%, and 1.5x ATR trailing stop-loss."""
    n = min(len(highs), len(lows), len(closes))
    if n < 2:
        return {
            "hv20Pct": None,
            "hv60Pct": None,
            "atr14": None,
            "atrPct": None,
            "stopLoss": None,
        }

    hv20 = _realized_vol_pct(closes, hv_window)
    hv60 = _realized_vol_pct(closes, 60)

    atr14: Optional[float] = None
    atr_pct: Optional[float] = None
    stop_loss: Optional[float] = None

    if n >= atr_window + 1:
        trs: List[float] = []
        start = n - atr_window
        for i in range(start, n):
            h = float(highs[i])
            l = float(lows[i])
            prev_c = float(closes[i - 1])
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
            if math.isfinite(tr) and tr >= 0:
                trs.append(tr)
        if trs:
            atr14 = round(sum(trs) / len(trs), 2)
            last_c = float(closes[-1])
            if last_c > 0:
                atr_pct = round((atr14 / last_c) * 100.0, 2)
                stop_loss = round(max(0.01, last_c - 1.5 * atr14), 2)

    return {
        "hv20Pct": hv20,
        "hv60Pct": hv60,
        "atr14": atr14,
        "atrPct": atr_pct,
        "stopLoss": stop_loss,
    }


def evaluate_candle_and_extension(
    open_t: float,
    high_t: float,
    low_t: float,
    close_t: float,
    ema50_t: float,
    min_close_pos: float = 0.60,
    max_ext_pct: float = 15.0,
) -> Dict[str, Any]:
    """Evaluate breakout candle close strength (anti-upper-wick fakeout) and EMA50 extension."""
    day_range = max(0.0, float(high_t) - float(low_t))
    if day_range > 1e-8:
        close_pos = max(0.0, min(1.0, (float(close_t) - float(low_t)) / day_range))
    else:
        close_pos = 1.0 if close_t >= open_t else 0.0

    ema50_ext_pct = ((float(close_t) / float(ema50_t)) - 1.0) * 100.0 if ema50_t > 0 else 0.0
    is_strong_close = close_pos >= min_close_pos
    is_overextended = ema50_ext_pct > max_ext_pct
    return {
        "closePos": round(close_pos, 2),
        "isStrongClose": is_strong_close,
        "ema50ExtPct": round(ema50_ext_pct, 1),
        "isOverextended": is_overextended,
    }


# ---------------------------------------------------------------------------
# 6. Market Regime & Relative Strength (RS)
# ---------------------------------------------------------------------------
def _ema_last(values: Sequence[float], span: int) -> Optional[float]:
    if len(values) < span:
        return None
    alpha = 2.0 / (span + 1.0)
    ema = float(values[0])
    for v in values[1:]:
        ema = alpha * float(v) + (1.0 - alpha) * ema
    return ema


def compute_market_regime(
    bench_closes: Sequence[float],
    bench_symbol: str,
    bench_name: str,
) -> Dict[str, Any]:
    """Classify overall market regime (BULL / NEUTRAL / BEAR) using EMA50 & SMA200."""
    n = len(bench_closes)
    if n < 50:
        return {
            "benchmark": bench_symbol,
            "benchmarkName": bench_name,
            "regime": "NEUTRAL",
            "labelZh": "🟡 數據不足（中性）",
            "adviceZh": "維持標準倉位紀律",
            "close": round(float(bench_closes[-1]), 2) if n else None,
            "ema50": None,
            "sma200": None,
            "ret20dPct": None,
            "ret63dPct": None,
        }

    last_c = float(bench_closes[-1])
    ema50 = _ema_last(bench_closes, 50)
    sma200 = (sum(float(x) for x in bench_closes[-200:]) / 200.0) if n >= 200 else None
    ret20 = ((last_c / float(bench_closes[-21])) - 1.0) * 100.0 if n >= 21 and bench_closes[-21] > 0 else None
    ret63 = ((last_c / float(bench_closes[-64])) - 1.0) * 100.0 if n >= 64 and bench_closes[-64] > 0 else None

    if ema50 is not None and sma200 is not None:
        if last_c > ema50 and ema50 > sma200:
            regime = "BULL"
            label_zh = "🟢 多頭進攻"
            advice_zh = "大市站穩 50/200 線，突破訊號順勢勝率較高"
        elif last_c < ema50 and last_c < sma200:
            regime = "BEAR"
            label_zh = "🔴 熊市防守"
            advice_zh = "大市處弱勢區，假突破率偏高，宜減半注碼或改看避險 Put"
        else:
            regime = "NEUTRAL"
            label_zh = "🟡 震盪控倉"
            advice_zh = "大市橫盤分化，優先只做 RS 強於大盤＋高量比龍頭"
    else:
        regime = "BULL" if (ema50 is not None and last_c > ema50) else "NEUTRAL"
        label_zh = "🟢 偏多格局" if regime == "BULL" else "🟡 震盪控倉"
        advice_zh = "留意大市均線支撐"

    return {
        "benchmark": bench_symbol,
        "benchmarkName": bench_name,
        "regime": regime,
        "labelZh": label_zh,
        "adviceZh": advice_zh,
        "close": round(last_c, 2),
        "ema50": round(ema50, 2) if ema50 is not None else None,
        "sma200": round(sma200, 2) if sma200 is not None else None,
        "ret20dPct": round(ret20, 2) if ret20 is not None else None,
        "ret63dPct": round(ret63, 2) if ret63 is not None else None,
    }


def compute_relative_strength(
    stock_closes: Sequence[float],
    bench_closes: Sequence[float],
    window: int = 63,
) -> Optional[float]:
    """Compute 63-trading-day (~1 quarter) excess return (%) vs benchmark index."""
    if len(stock_closes) <= window or len(bench_closes) <= window:
        return None
    s0, s1 = float(stock_closes[-(window + 1)]), float(stock_closes[-1])
    b0, b1 = float(bench_closes[-(window + 1)]), float(bench_closes[-1])
    if s0 <= 0 or b0 <= 0:
        return None
    s_ret = ((s1 / s0) - 1.0) * 100.0
    b_ret = ((b1 / b0) - 1.0) * 100.0
    return round(s_ret - b_ret, 1)


# ---------------------------------------------------------------------------
# 7. Causal 2-Year Walk-Forward Backtest (5-Dimension Strategy)
# ---------------------------------------------------------------------------
def _summarize_horizon(returns: Sequence[float]) -> Dict[str, Any]:
    if not returns:
        return {
            "count": 0,
            "winRatePct": 0.0,
            "avgReturnPct": 0.0,
            "medianReturnPct": 0.0,
            "profitFactor": 0.0,
        }
    n = len(returns)
    wins = [r for r in returns if r > 0]
    losses = [r for r in returns if r < 0]
    sorted_r = sorted(returns)
    mid = n // 2
    median = sorted_r[mid] if n % 2 == 1 else (sorted_r[mid - 1] + sorted_r[mid]) / 2.0
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    pf = round(gross_profit / gross_loss, 2) if gross_loss > 1e-6 else (9.99 if gross_profit > 0 else 0.0)
    return {
        "count": n,
        "winRatePct": round((len(wins) / n) * 100.0, 1),
        "avgReturnPct": round(sum(returns) / n, 2),
        "medianReturnPct": round(median, 2),
        "profitFactor": pf,
    }


def backtest_five_dim_universe(
    ohlcv_series_map: Mapping[str, Dict[str, Sequence[float]]],
    min_close_pos: float = 0.60,
    cooldown_bars: int = 10,
) -> Dict[str, Any]:
    """Run strictly causal historical backtest of the 5-Dimension strategy across downloaded 2Y bars.

    Each entry in `ohlcv_series_map` has lists: `open`, `high`, `low`, `close`, `volume`.
    Evaluates forward 5D / 10D / 20D close-to-close returns with cooldown to avoid double counting
    consecutive breakout days on the same stock.
    """
    rets_5: List[float] = []
    rets_10: List[float] = []
    rets_20: List[float] = []
    raw_rets_10: List[float] = []  # Baseline without strong-close filter for comparison
    stocks_tested = 0
    total_signals = 0

    alpha50 = 2.0 / 51.0

    for _, cols in ohlcv_series_map.items():
        opens = cols.get("open") or ()
        highs = cols.get("high") or ()
        lows = cols.get("low") or ()
        closes = cols.get("close") or ()
        vols = cols.get("volume") or ()
        n = min(len(opens), len(highs), len(lows), len(closes), len(vols))
        if n < 225:
            continue
        stocks_tested += 1

        # Precompute EMA50 and prefix sums for SMA200 & 20-day avg vol in O(N)
        ema50 = [0.0] * n
        ema50[0] = float(closes[0])
        c_prefix = [0.0] * (n + 1)
        v_prefix = [0.0] * (n + 1)
        c_prefix[1] = float(closes[0])
        v_prefix[1] = float(vols[0])
        for i in range(1, n):
            ci = float(closes[i])
            vi = float(vols[i])
            ema50[i] = alpha50 * ci + (1.0 - alpha50) * ema50[i - 1]
            c_prefix[i + 1] = c_prefix[i] + ci
            v_prefix[i + 1] = v_prefix[i] + vi

        last_sig_idx = -999
        last_raw_idx = -999
        # Stop 20 bars before the end so 20D forward return is strictly realized
        for i in range(200, n - 20):
            close_t = float(closes[i])
            close_prev = float(closes[i - 1])
            open_t = float(opens[i])
            high_t = float(highs[i])
            low_t = float(lows[i])
            vol_t = float(vols[i])
            if close_prev <= 0 or vol_t <= 0:
                continue

            sma200_t = (c_prefix[i + 1] - c_prefix[i + 1 - 200]) / 200.0
            if not (close_t > ema50[i] and ema50[i] > sma200_t):
                continue
            if not (close_t > close_prev and close_t > open_t):
                continue

            prev_20_vol_avg = (v_prefix[i] - v_prefix[i - 20]) / 20.0
            if prev_20_vol_avg <= 0 or vol_t < 1.5 * prev_20_vol_avg:
                continue

            pre_3_vol_avg = (v_prefix[i] - v_prefix[i - 3]) / 3.0
            if pre_3_vol_avg >= prev_20_vol_avg:
                continue

            prev_20_high = max(float(highs[j]) for j in range(i - 20, i))
            if close_t <= prev_20_high:
                continue

            r10 = ((float(closes[i + 10]) / close_t) - 1.0) * 100.0
            if i - last_raw_idx >= cooldown_bars:
                raw_rets_10.append(r10)
                last_raw_idx = i

            day_rng = max(0.0, high_t - low_t)
            close_pos = ((close_t - low_t) / day_rng) if day_rng > 1e-8 else 1.0
            if close_pos < min_close_pos:
                continue

            if i - last_sig_idx < cooldown_bars:
                continue
            last_sig_idx = i
            total_signals += 1

            rets_5.append(((float(closes[i + 5]) / close_t) - 1.0) * 100.0)
            rets_10.append(r10)
            rets_20.append(((float(closes[i + 20]) / close_t) - 1.0) * 100.0)

    return {
        "ok": total_signals > 0,
        "stocksEvaluated": stocks_tested,
        "totalSignals": total_signals,
        "minClosePos": min_close_pos,
        "horizon5d": _summarize_horizon(rets_5),
        "horizon10d": _summarize_horizon(rets_10),
        "horizon20d": _summarize_horizon(rets_20),
        "baselineRaw10d": _summarize_horizon(raw_rets_10),
    }


def backtest_hk_bear_breakdown_universe(
    ohlcv_series_map: Mapping[str, Dict[str, Sequence[float]]],
    max_close_pos: float = 0.40,
    min_vol_ratio: float = 1.3,
    min_avg_turnover_hkd: float = 20_000_000.0,
    cooldown_bars: int = 10,
) -> Dict[str, Any]:
    """Run strictly causal 2-year shadow backtest for HK Bear Breakdown (short direction).

    Completely isolated from the long 5-Dimension backtest.
    Short return at horizon h is ((close_t - close_{t+h}) / close_t) * 100.
    """
    rets_5: List[float] = []
    rets_10: List[float] = []
    rets_20: List[float] = []
    stocks_tested = 0
    total_signals = 0

    alpha50 = 2.0 / 51.0

    for _, cols in ohlcv_series_map.items():
        opens = cols.get("open") or ()
        highs = cols.get("high") or ()
        lows = cols.get("low") or ()
        closes = cols.get("close") or ()
        vols = cols.get("volume") or ()
        n = min(len(opens), len(highs), len(lows), len(closes), len(vols))
        if n < 225:
            continue
        stocks_tested += 1

        ema50 = [0.0] * n
        ema50[0] = float(closes[0])
        c_prefix = [0.0] * (n + 1)
        v_prefix = [0.0] * (n + 1)
        to_prefix = [0.0] * (n + 1)
        c_prefix[1] = float(closes[0])
        v_prefix[1] = float(vols[0])
        to_prefix[1] = float(closes[0]) * float(vols[0])
        for i in range(1, n):
            ci = float(closes[i])
            vi = float(vols[i])
            ema50[i] = alpha50 * ci + (1.0 - alpha50) * ema50[i - 1]
            c_prefix[i + 1] = c_prefix[i] + ci
            v_prefix[i + 1] = v_prefix[i] + vi
            to_prefix[i + 1] = to_prefix[i] + (ci * vi)

        last_sig_idx = -999
        for i in range(200, n - 20):
            close_t = float(closes[i])
            close_prev = float(closes[i - 1])
            open_t = float(opens[i])
            high_t = float(highs[i])
            low_t = float(lows[i])
            vol_t = float(vols[i])
            if close_t <= 0 or close_prev <= 0 or vol_t <= 0:
                continue

            # 1. Bear trend: Close < EMA50 < SMA200
            sma200_t = (c_prefix[i + 1] - c_prefix[i + 1 - 200]) / 200.0
            if not (close_t < ema50[i] and ema50[i] < sma200_t):
                continue

            # 2. Weak bearish candle: Close < prev close, Close < Open, close_pos <= max_close_pos
            if not (close_t < close_prev and close_t < open_t):
                continue
            day_rng = max(0.0, high_t - low_t)
            close_pos = ((close_t - low_t) / day_rng) if day_rng > 1e-8 else 0.0
            if close_pos > max_close_pos:
                continue

            # 3. Breakdown below prior 20-day low (excluding today)
            prev_20_low = min(float(lows[j]) for j in range(i - 20, i))
            if close_t >= prev_20_low:
                continue

            # 4. Volume expansion >= 1.3x prior 20-day avg volume
            prev_20_vol_avg = (v_prefix[i] - v_prefix[i - 20]) / 20.0
            if prev_20_vol_avg <= 0 or vol_t < min_vol_ratio * prev_20_vol_avg:
                continue

            # 5. Liquidity floor: recent 20-day avg turnover >= HK$20M
            avg_turnover_20d = (to_prefix[i + 1] - to_prefix[i + 1 - 20]) / 20.0
            if avg_turnover_20d < min_avg_turnover_hkd:
                continue

            if i - last_sig_idx < cooldown_bars:
                continue
            last_sig_idx = i
            total_signals += 1

            # Short-direction forward returns (profit when price falls)
            rets_5.append(((close_t - float(closes[i + 5])) / close_t) * 100.0)
            rets_10.append(((close_t - float(closes[i + 10])) / close_t) * 100.0)
            rets_20.append(((close_t - float(closes[i + 20])) / close_t) * 100.0)

    return {
        "ok": total_signals > 0,
        "direction": "SHORT",
        "stocksEvaluated": stocks_tested,
        "totalSignals": total_signals,
        "maxClosePos": max_close_pos,
        "minAvgTurnoverM": round(min_avg_turnover_hkd / 1_000_000.0, 2),
        "horizon5d": _summarize_horizon(rets_5),
        "horizon10d": _summarize_horizon(rets_10),
        "horizon20d": _summarize_horizon(rets_20),
    }


# ---------------------------------------------------------------------------
# 8. Rolling Signal History Tracker & Holiday Anti-Duplicate Guard
# ---------------------------------------------------------------------------
def is_duplicate_trade_date(
    previous_trade_date: Optional[str],
    current_trade_date: Optional[str],
) -> bool:
    """Return True if current scan has the same market trade date as the previous snapshot (holiday)."""
    if not previous_trade_date or not current_trade_date:
        return False
    return str(previous_trade_date).strip() == str(current_trade_date).strip()


def update_signal_history(
    existing_history: Optional[Sequence[Dict[str, Any]]],
    trade_date: str,
    new_entries: Sequence[Dict[str, Any]],
    latest_prices: Mapping[str, float],
    max_dates: int = 15,
) -> List[Dict[str, Any]]:
    """Merge today's signals into rolling history and update realized return % for all entries."""
    merged_by_key: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    for item in existing_history or []:
        dt = str(item.get("tradeDate") or "").strip()
        sym = str(item.get("ticker") or "").strip()
        src = str(item.get("source") or "").strip()
        if not dt or not sym:
            continue
        merged_by_key[(dt, sym, src)] = dict(item)

    for entry in new_entries:
        sym = str(entry.get("ticker") or "").strip()
        src = str(entry.get("source") or "").strip()
        if not sym:
            continue
        merged_by_key[(trade_date, sym, src)] = {
            "tradeDate": trade_date,
            "ticker": sym,
            "name": str(entry.get("name") or sym),
            "source": src,
            "entryClose": round(float(entry.get("entryClose") or 0.0), 2),
            "detail": str(entry.get("detail") or ""),
            "tvUrl": str(entry.get("tvUrl") or ""),
        }

    # Keep only the most recent `max_dates` distinct trade dates
    unique_dates = sorted({k[0] for k in merged_by_key.keys()}, reverse=True)[:max_dates]
    allowed_dates = set(unique_dates)

    ref_dt = _parse_iso_date(trade_date)
    out: List[Dict[str, Any]] = []
    for (dt, sym, _), rec in merged_by_key.items():
        if dt not in allowed_dates:
            continue
        entry_c = float(rec.get("entryClose") or 0.0)
        cur_c = latest_prices.get(sym)
        if cur_c is None and sym.endswith(".HK"):
            cur_c = latest_prices.get(sym.replace(".HK", ""))
        if cur_c is None:
            cur_c = latest_prices.get(sym.replace(".", "-"))
        if cur_c is None and entry_c > 0:
            cur_c = entry_c

        ret_pct = round(((float(cur_c) / entry_c) - 1.0) * 100.0, 2) if (entry_c > 0 and cur_c) else 0.0
        rec_dt = _parse_iso_date(dt)
        days_held = max(0, (ref_dt - rec_dt).days) if (ref_dt and rec_dt) else 0
        rec["latestClose"] = round(float(cur_c), 2) if cur_c else entry_c
        rec["returnPct"] = ret_pct
        rec["daysHeld"] = days_held
        out.append(rec)

    out.sort(key=lambda r: (r["tradeDate"], r["returnPct"]), reverse=True)
    return out
