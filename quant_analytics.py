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

from datetime import date, datetime, timedelta, timezone
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]


_US_EASTERN_FALLBACK = timezone(timedelta(hours=-5))


def _get_us_eastern_tz():
    if ZoneInfo is not None:
        try:
            return ZoneInfo("America/New_York")
        except Exception:
            pass
    return _US_EASTERN_FALLBACK


def us_market_today() -> date:
    """Return the current calendar date in US Eastern (America/New_York) timezone."""
    return datetime.now(_get_us_eastern_tz()).date()


def _to_finite_float(val: Any) -> Optional[float]:
    """Safely convert val to a finite float, rejecting None, bool, NaN, inf, and non-numerics."""
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _to_positive_finite_float(val: Any) -> float:
    """Return positive finite float or 0.0 when missing/invalid/non-positive."""
    num = _to_finite_float(val)
    return num if (num is not None and num > 0.0) else 0.0


# ---------------------------------------------------------------------------
# 1. Options Quote Quality & Microstructure
# ---------------------------------------------------------------------------
def evaluate_option_quote(
    bid: Optional[float],
    ask: Optional[float],
    last_price: Optional[float],
    max_mid_spread_pct: float = 35.0,
    max_acceptable_spread_pct: float = 50.0,
) -> Dict[str, Any]:
    """Evaluate option mid-price, bid-ask spread %, liquidity tier, and buy/sell lean.

    Defensive guards:
    - Missing / 0 / NaN / inf / negative / non-numeric quotes are sanitized cleanly.
    - Crossed quotes (bid > ask > 0) are explicitly flagged (liquidity='CROSSED', isCrossed=True,
      isIlliquid=True) and never produce a fabricated mid-price or ask-based fallback.
    - One-sided quotes (e.g. bid=0, ask>0, lastPrice=0) never fabricate a price from ask alone.
    - Wide two-sided spreads (> max_mid_spread_pct) fall back to lastPrice when available;
      spreads above max_acceptable_spread_pct are marked isIlliquid=True for caller filtering.
    """
    b = _to_positive_finite_float(bid)
    a = _to_positive_finite_float(ask)
    lp = _to_positive_finite_float(last_price)

    is_crossed = b > 0.0 and a > 0.0 and b > a
    has_two_sided = b > 0.0 and a >= b and a > 0.0

    mid: Optional[float] = None
    spread_pct: Optional[float] = None
    if has_two_sided:
        mid = round((b + a) / 2.0, 4)
        spread_pct = round(((a - b) / mid) * 100.0, 1) if mid > 0 else None

    if is_crossed:
        liquidity = "CROSSED"
    elif spread_pct is None:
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

    # Effective mark price:
    # - Valid two-sided quote within max_mid_spread_pct -> mid
    # - Wide two-sided quote (> max_mid_spread_pct) -> lastPrice if positive, else mid
    # - Crossed or one-sided / missing book -> lastPrice if positive, else 0.0 (never bare ask)
    if has_two_sided and mid is not None and spread_pct is not None and spread_pct <= max_mid_spread_pct:
        effective_price = mid
        price_source = "MID"
    elif lp > 0.0:
        effective_price = lp
        price_source = "LAST"
    elif has_two_sided and mid is not None:
        effective_price = mid
        price_source = "MID"
    else:
        effective_price = 0.0
        price_source = "NONE"

    is_illiquid = (
        is_crossed
        or effective_price <= 0.0
        or (spread_pct is not None and spread_pct > max_acceptable_spread_pct)
    )

    return {
        "bid": round(b, 2) if b > 0 else None,
        "ask": round(a, 2) if a > 0 else None,
        "midPrice": round(mid, 2) if (mid is not None and mid > 0) else None,
        "effectivePrice": round(effective_price, 2) if effective_price > 0 else 0.0,
        "spreadPct": spread_pct,
        "liquidity": liquidity,
        "sideBias": side_bias,
        "sideBiasZh": side_bias_zh,
        "isCrossed": is_crossed,
        "isIlliquid": is_illiquid,
        "priceSource": price_source,
    }


# ---------------------------------------------------------------------------
# 2. IV vs HV Assessment
# ---------------------------------------------------------------------------
def compute_iv_hv_assessment(
    iv_pct: Optional[float],
    hv20_pct: Optional[float],
) -> Dict[str, Any]:
    """Compare option Implied Volatility against 20-day realized Historical Volatility."""
    iv_val = _to_finite_float(iv_pct)
    hv_val = _to_finite_float(hv20_pct)
    if iv_val is None or hv_val is None or iv_val <= 0.0 or hv_val <= 1.0:
        return {
            "ivHvRatio": None,
            "ivVerdict": "UNKNOWN",
            "ivVerdictZh": "波幅數據不足",
            "strategyHint": "建議對照正股波動度評估權利金成本",
        }

    raw_ratio = iv_val / hv_val
    if not math.isfinite(raw_ratio) or raw_ratio <= 0.0:
        return {
            "ivHvRatio": None,
            "ivVerdict": "UNKNOWN",
            "ivVerdictZh": "波幅數據不足",
            "strategyHint": "建議對照正股波動度評估權利金成本",
        }

    ratio = round(raw_ratio, 2)
    if ratio <= 0.0:
        return {
            "ivHvRatio": None,
            "ivVerdict": "UNKNOWN",
            "ivVerdictZh": "波幅數據不足",
            "strategyHint": "建議對照正股波動度評估權利金成本",
        }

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
def _datetime_to_market_date(dt: datetime) -> Optional[date]:
    """Convert a datetime/Timestamp safely to a calendar date (handling NaT & timezones).

    - Rejects NaT-like objects where .date() fails or does not return a plain date.
    - For timezone-aware timestamps with a non-midnight time component (e.g. UTC evening release),
      converts to US Eastern (America/New_York) before extracting the calendar date.
    - Preserves midnight UTC date-only timestamps (00:00:00+00:00) without shifting them back a day.
    """
    try:
        # Guard pandas.NaT (which subclasses datetime and evaluates NaT != NaT)
        if dt != dt:
            return None
        if dt.tzinfo is not None:
            is_midnight = (dt.hour, dt.minute, dt.second, dt.microsecond) == (0, 0, 0, 0)
            utc_offset = dt.utcoffset()
            if not (is_midnight and utc_offset == timedelta(0)):
                dt = dt.astimezone(_get_us_eastern_tz())
        res = dt.date()
    except (ValueError, TypeError, OverflowError):
        return None
    if type(res) is not date:
        return None
    return res


def parse_iso_date(val: Any) -> Optional[date]:
    """Parse date, datetime/Timestamp, or ISO-8601 date/datetime string safely into a date."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, datetime):
        return _datetime_to_market_date(val)
    if isinstance(val, date):
        return val if type(val) is date else None
    if isinstance(val, (int, float)):
        return None

    s = str(val).strip()
    if not s or s.lower() in ("nat", "nan", "none", "null", "n/a"):
        return None

    # Handle ISO-8601 strings (date-only or datetime with optional Z / timezone offset)
    if "T" in s or "t" in s or " " in s or s.endswith(("Z", "z")):
        iso_candidate = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
        try:
            dt = datetime.fromisoformat(iso_candidate)
            return _datetime_to_market_date(dt)
        except ValueError:
            pass
        # Also allow YYYY/MM/DD HH:MM:SS prefix
        date_part = s.split("T", 1)[0].split(" ", 1)[0]
        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(date_part, fmt).date()
            except ValueError:
                continue
        return None

    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _parse_iso_date(val: Any) -> Optional[date]:
    return parse_iso_date(val)


def check_earnings_crush_risk(
    expiry_str: Optional[str],
    earnings_date_str: Optional[str],
    ref_date: Any,
) -> Dict[str, Any]:
    """Flag contracts whose expiry crosses an upcoming earnings announcement (IV Crush risk)."""
    ref_dt = parse_iso_date(ref_date)
    earn_dt = parse_iso_date(earnings_date_str)
    exp_dt = parse_iso_date(expiry_str)

    if ref_dt is None or earn_dt is None:
        return {
            "earningsDate": None,
            "daysToEarnings": None,
            "crossesEarnings": False,
            "earningsWarning": None,
        }

    days_to_earn = (earn_dt - ref_dt).days
    if days_to_earn < 0:
        return {
            "earningsDate": None,
            "daysToEarnings": None,
            "crossesEarnings": False,
            "earningsWarning": None,
        }

    crosses = exp_dt is not None and (exp_dt >= ref_dt) and (earn_dt <= exp_dt)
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
    spot = _to_finite_float(spot_price)
    if spot is None or spot <= 0.0:
        return {
            "callWall": None,
            "callWallOi": 0,
            "putWall": None,
            "putWallOi": 0,
            "maxPain": None,
        }

    # Restrict to realistic strikes around spot [0.70x, 1.35x] to ignore stale LEAPS/split noise
    lo, hi = spot * 0.70, spot * 1.35
    c_oi: Dict[float, float] = {}
    for k, v in (call_oi_by_strike or {}).items():
        kf = _to_finite_float(k)
        vf = _to_finite_float(v)
        if kf is not None and vf is not None and lo <= kf <= hi and vf > 0.0:
            c_oi[kf] = c_oi.get(kf, 0.0) + vf
    p_oi: Dict[float, float] = {}
    for k, v in (put_oi_by_strike or {}).items():
        kf = _to_finite_float(k)
        vf = _to_finite_float(v)
        if kf is not None and vf is not None and lo <= kf <= hi and vf > 0.0:
            p_oi[kf] = p_oi.get(kf, 0.0) + vf

    # Call Wall: highest Call OI at or above 98% of spot (overhead resistance)
    call_candidates = {k: v for k, v in c_oi.items() if k >= spot * 0.98} or c_oi
    call_wall, call_wall_oi = (
        max(call_candidates.items(), key=lambda kv: (kv[1], -abs(kv[0] - spot)))
        if call_candidates
        else (None, 0.0)
    )

    # Put Wall: highest Put OI at or below 102% of spot (downside support)
    put_candidates = {k: v for k, v in p_oi.items() if k <= spot * 1.02} or p_oi
    put_wall, put_wall_oi = (
        max(put_candidates.items(), key=lambda kv: (kv[1], -abs(kv[0] - spot)))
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
    if window < 2 or len(closes) < window + 1:
        return None
    slice_c = closes[-(window + 1) :]
    log_rets: List[float] = []
    for i in range(1, len(slice_c)):
        prev = _to_finite_float(slice_c[i - 1])
        cur = _to_finite_float(slice_c[i])
        if prev is None or cur is None or prev <= 0.0 or cur <= 0.0:
            return None
        lr = math.log(cur / prev)
        if not math.isfinite(lr):
            return None
        log_rets.append(lr)
    if len(log_rets) < 2:
        return None
    mean_r = sum(log_rets) / len(log_rets)
    var = sum((r - mean_r) ** 2 for r in log_rets) / (len(log_rets) - 1)
    if not math.isfinite(var) or var < 0.0:
        return None
    vol_pct = math.sqrt(var * 252.0) * 100.0
    if not math.isfinite(vol_pct):
        return None
    return round(vol_pct, 1)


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

    if atr_window >= 1 and n >= atr_window + 1:
        trs: List[float] = []
        start = n - atr_window
        for i in range(start, n):
            h = _to_finite_float(highs[i])
            l = _to_finite_float(lows[i])
            prev_c = _to_finite_float(closes[i - 1])
            if h is None or l is None or prev_c is None or h < 0.0 or l < 0.0 or prev_c <= 0.0:
                continue
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
            if math.isfinite(tr) and tr >= 0.0:
                trs.append(tr)
        if trs:
            atr_val = sum(trs) / len(trs)
            if math.isfinite(atr_val) and atr_val >= 0.0:
                atr14 = round(atr_val, 2)
                last_c = _to_finite_float(closes[-1])
                if last_c is not None and last_c > 0.0:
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
    o_val = _to_finite_float(open_t)
    h_val = _to_finite_float(high_t)
    l_val = _to_finite_float(low_t)
    c_val = _to_finite_float(close_t)
    e_val = _to_finite_float(ema50_t)

    if c_val is None or h_val is None or l_val is None:
        close_pos = 0.0
    else:
        day_range = max(0.0, h_val - l_val)
        if day_range > 1e-8:
            close_pos = max(0.0, min(1.0, (c_val - l_val) / day_range))
        else:
            close_pos = 1.0 if (o_val is not None and c_val >= o_val) else 0.0

    if c_val is not None and e_val is not None and e_val > 0.0:
        raw_ext = ((c_val / e_val) - 1.0) * 100.0
        ema50_ext_pct = raw_ext if math.isfinite(raw_ext) else 0.0
    else:
        ema50_ext_pct = 0.0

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


def _normalize_signal_direction_side(
    raw_direction: Any = None,
    raw_side: Any = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Normalize optional signal direction ('LONG'/'SHORT') and option side ('CALL'/'PUT')."""
    direction: Optional[str] = None
    side: Optional[str] = None

    if raw_direction is not None:
        up = str(raw_direction).strip().upper()
        if up in ("LONG", "CALL", "BULL", "BUY"):
            direction = "LONG"
        elif up in ("SHORT", "PUT", "BEAR", "SELL"):
            direction = "SHORT"

    if raw_side is not None:
        up = str(raw_side).strip().upper()
        if up in ("CALL", "LONG", "BULL"):
            side = "CALL"
        elif up in ("PUT", "SHORT", "BEAR"):
            side = "PUT"

    if direction is None and side is not None:
        direction = "SHORT" if side == "PUT" else "LONG"
    if side is None and direction is not None:
        side = "PUT" if direction == "SHORT" else "CALL"

    return direction, side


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
        if not isinstance(item, Mapping):
            continue
        dt = str(item.get("tradeDate") or "").strip()
        sym = str(item.get("ticker") or "").strip()
        src = str(item.get("source") or "").strip()
        if not dt or not sym:
            continue
        merged_by_key[(dt, sym, src)] = dict(item)

    for entry in new_entries:
        if not isinstance(entry, Mapping):
            continue
        sym = str(entry.get("ticker") or "").strip()
        src = str(entry.get("source") or "").strip()
        if not sym:
            continue
        entry_close_raw = _to_finite_float(entry.get("entryClose"))
        entry_close_clean = entry_close_raw if (entry_close_raw is not None and entry_close_raw > 0.0) else None
        rec_new: Dict[str, Any] = {
            "tradeDate": trade_date,
            "ticker": sym,
            "name": str(entry.get("name") or sym),
            "source": src,
            "entryClose": round(entry_close_clean, 2) if entry_close_clean is not None else 0.0,
            "detail": str(entry.get("detail") or ""),
            "tvUrl": str(entry.get("tvUrl") or ""),
        }

        has_meta_fields = any(
            k in entry for k in ("direction", "side", "ivHvRatio", "callFlowPct")
        )
        if has_meta_fields:
            direction, side = _normalize_signal_direction_side(
                entry.get("direction"),
                entry.get("side"),
            )
            iv_hv_raw = _to_finite_float(entry.get("ivHvRatio"))
            iv_hv_clean = round(iv_hv_raw, 2) if (iv_hv_raw is not None and iv_hv_raw > 0.0) else None
            call_flow_raw = _to_finite_float(entry.get("callFlowPct"))
            call_flow_clean = (
                round(call_flow_raw, 1)
                if (call_flow_raw is not None and 0.0 <= call_flow_raw <= 100.0)
                else None
            )
            rec_new["direction"] = direction
            rec_new["side"] = side
            rec_new["ivHvRatio"] = iv_hv_clean
            rec_new["callFlowPct"] = call_flow_clean

        merged_by_key[(trade_date, sym, src)] = rec_new

    try:
        safe_max_dates = max(1, int(max_dates))
    except (TypeError, ValueError):
        safe_max_dates = 15

    # Keep only the most recent `safe_max_dates` distinct trade dates
    unique_dates = sorted({k[0] for k in merged_by_key.keys()}, reverse=True)[:safe_max_dates]
    allowed_dates = set(unique_dates)

    ref_dt = _parse_iso_date(trade_date)
    out: List[Dict[str, Any]] = []
    for (dt, sym, _), rec in merged_by_key.items():
        if dt not in allowed_dates:
            continue
        entry_c_raw = _to_finite_float(rec.get("entryClose"))
        entry_c = entry_c_raw if (entry_c_raw is not None and entry_c_raw > 0.0) else 0.0
        cur_c_lookup = latest_prices.get(sym)
        if cur_c_lookup is None and sym.endswith(".HK"):
            cur_c_lookup = latest_prices.get(sym.replace(".HK", ""))
        if cur_c_lookup is None:
            cur_c_lookup = latest_prices.get(sym.replace(".", "-"))
        cur_c_raw = _to_finite_float(cur_c_lookup)
        cur_c = cur_c_raw if (cur_c_raw is not None and cur_c_raw > 0.0) else None
        if cur_c is None and entry_c > 0.0:
            cur_c = entry_c

        rec_dir, rec_side = _normalize_signal_direction_side(
            rec.get("direction"),
            rec.get("side"),
        )
        is_short = (rec_dir == "SHORT") or (rec_side == "PUT")
        if entry_c > 0.0 and cur_c is not None and cur_c > 0.0:
            raw_ret = ((entry_c - cur_c) / entry_c) * 100.0 if is_short else ((cur_c / entry_c) - 1.0) * 100.0
            ret_pct = round(raw_ret, 2) if math.isfinite(raw_ret) else 0.0
        else:
            ret_pct = 0.0

        rec_dt = _parse_iso_date(dt)
        days_held = max(0, (ref_dt - rec_dt).days) if (ref_dt and rec_dt) else 0
        rec["latestClose"] = round(cur_c, 2) if cur_c is not None else round(entry_c, 2)
        rec["returnPct"] = ret_pct
        rec["daysHeld"] = days_held
        out.append(rec)

    out.sort(key=lambda r: (r["tradeDate"], r["returnPct"]), reverse=True)
    return out
