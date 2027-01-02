#!/usr/bin/env python3
"""Sync optional HKSmallCapRadar output (JSON/CSV) into docs/data/hk_extra_universe.json.

Features:
- Supports explicit `--input <path>` or auto-discovery of common sibling HKSmallCapRadar paths.
- Safely skips and exits 0 when no input file is found (never blocks daily_scan.yml).
- Normalizes HK equity codes strictly to 4-digit `XXXX.HK` (0001.HK–9999.HK).
- Excludes risk/corporate-action targets containing 供股、合股、攤薄、清盤、除牌、停牌 or suspension flags.
- Preserves default entries (0992.HK, 1024.HK, 6618.HK), merges & deduplicates, and caps total size (`--max-items`, default 50).
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_PATH = REPO_ROOT / "docs" / "data" / "hk_extra_universe.json"

DEFAULT_INPUT_CANDIDATES: Tuple[Path, ...] = (
    REPO_ROOT.parent / "HKSmallCapRadar" / "docs" / "data" / "hk_smallcap_data.json",
    REPO_ROOT.parent / "HKSmallCapRadar" / "docs" / "data" / "hk_smallcap_candidates.json",
    REPO_ROOT.parent / "HKSmallCapRadar" / "data" / "hk_smallcap_data.json",
    REPO_ROOT.parent / "HKSmallCapRadar" / "output" / "hk_smallcap_data.json",
    REPO_ROOT.parent / "HKSmallCapRadar" / "docs" / "data" / "hk_smallcap_data.csv",
    REPO_ROOT.parent / "HKSmallCapRadar" / "data" / "hk_smallcap_data.csv",
    REPO_ROOT / "docs" / "data" / "hk_smallcap_data.json",
)

DEFAULT_PRESERVED_STOCKS: Dict[str, Dict[str, Any]] = {
    "0992.HK": {
        "name": "聯想集團",
        "sector": "科技硬體",
        "stockConnect": True,
    },
    "1024.HK": {
        "name": "快手-W",
        "sector": "互聯網/內容",
        "stockConnect": True,
    },
    "6618.HK": {
        "name": "京東健康",
        "sector": "醫療健康",
        "stockConnect": True,
    },
}

DEFAULT_COMMENT = "可選本地補充港股清單（與 HK_MAJOR_STOCKS 及 Wikipedia 恒指成份股合併去重）"

RISK_KEYWORDS_ZH: Tuple[str, ...] = (
    "供股",
    "合股",
    "攤薄",
    "清盤",
    "除牌",
    "停牌",
)

RISK_STATUS_KEYWORDS_EN: Tuple[str, ...] = (
    "suspended",
    "suspend",
    "halted",
    "delisted",
    "delist",
    "winding up",
    "liquidation",
    "rights issue",
    "consolidation",
)

SUSPENSION_BOOL_KEYS: Tuple[str, ...] = (
    "suspended",
    "isSuspended",
    "is_suspended",
    "halted",
    "isHalted",
    "is_halted",
    "delisted",
    "isDelisted",
    "is_delisted",
)

TEXT_INSPECT_KEYS: Tuple[str, ...] = (
    "name",
    "company",
    "stock_name",
    "stockName",
    "title",
    "status",
    "tradingStatus",
    "trading_status",
    "warning",
    "warnings",
    "risk",
    "risks",
    "riskFlags",
    "risk_flags",
    "riskSummary",
    "risk_summary",
    "flags",
    "tags",
    "events",
    "corporateActions",
    "corporate_actions",
    "note",
    "notes",
    "reason",
    "reasons",
    "announcement",
    "announcements",
)

HKT = timezone(timedelta(hours=8))
MAX_VALID_STOP_LOSS_PCT = 50.0


def _clean_text(val: Any) -> str:
    """Return stripped text for valid non-empty strings/scalars; return '' for None/bool/NaN/null-like."""
    if val is None or isinstance(val, bool):
        return ""
    if isinstance(val, float) and not math.isfinite(val):
        return ""
    text = str(val).strip()
    if text.lower() in {"", "nan", "none", "null", "inf", "-inf", "infinity", "-infinity"}:
        return ""
    return text


def _parse_finite_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        return num if math.isfinite(num) else None
    if isinstance(val, str):
        s = val.strip().rstrip("%").strip()
        if not s:
            return None
        try:
            num = float(s)
        except ValueError:
            return None
        return num if math.isfinite(num) else None
    return None


def sanitize_stop_loss_pct(
    raw_pct: Any = None,
    close: Any = None,
    stop_loss: Any = None,
    max_pct: float = MAX_VALID_STOP_LOSS_PCT,
) -> Optional[float]:
    """Validate/compute a bounded long stop-loss distance percentage in (0, max_pct].

    Rejects None, NaN, inf, 0, negative, inverted (stop_loss >= close), and extreme (> max_pct or >= 100) values.
    """
    pct = _parse_finite_float(raw_pct)
    if pct is None and close is not None and stop_loss is not None:
        c_val = _parse_finite_float(close)
        sl_val = _parse_finite_float(stop_loss)
        if c_val is None or sl_val is None or c_val <= 0.0 or sl_val <= 0.0 or sl_val >= c_val:
            return None
        pct = ((c_val - sl_val) / c_val) * 100.0

    if pct is None or not math.isfinite(pct):
        return None
    upper = min(float(max_pct), 100.0)
    rounded = round(pct, 2)
    if rounded <= 0.0 or rounded >= 100.0 or rounded > upper:
        return None
    return rounded


def normalize_hk_ticker_4digit(raw: Any) -> Optional[str]:
    """Normalize any HK ticker format (e.g. 992, 0992, 00992.HK, HKEX:992) to 4-digit `XXXX.HK`."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        text = str(raw)
    elif isinstance(raw, float):
        if not math.isfinite(raw) or not raw.is_integer():
            return None
        text = str(int(raw))
    else:
        text = str(raw).strip().upper()
    if not text:
        return None
    match = re.fullmatch(r"(?:(?:HKEX|SEHK|HKG):\s*)?0*(\d{1,5})(?:\.HKG?)?", text)
    if not match:
        return None
    num = int(match.group(1))
    if num <= 0 or num > 9999:
        return None
    return f"{num:04d}.HK"


def _is_truthy_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return math.isfinite(val) and val != 0
    if isinstance(val, str):
        return val.strip().lower() in {"1", "true", "yes", "y", "suspended", "halted", "delisted", "停牌", "除牌"}
    return False


def _parse_optional_bool(val: Any) -> Optional[bool]:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        if not math.isfinite(val):
            return None
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in {"1", "true", "yes", "y", "是"}:
            return True
        if low in {"0", "false", "no", "n", "否"}:
            return False
    return None


def _flatten_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, (list, tuple, set)):
        return " ".join(_flatten_text(x) for x in val)
    if isinstance(val, dict):
        return " ".join(_flatten_text(v) for v in val.values())
    return str(val)


def is_excluded_record(record: Dict[str, Any]) -> Tuple[bool, str]:
    """Return (True, reason) if record contains dilution/liquidation/delisting/suspension risks."""
    for key in SUSPENSION_BOOL_KEYS:
        if key in record and _is_truthy_flag(record.get(key)):
            return True, f"flag:{key}"

    chunks: List[str] = []
    for key in TEXT_INSPECT_KEYS:
        if key in record and record.get(key) is not None:
            chunks.append(_flatten_text(record.get(key)))
    combined = " ".join(chunks)
    if combined:
        for kw in RISK_KEYWORDS_ZH:
            if kw in combined:
                return True, f"keyword:{kw}"
        combined_lower = combined.lower()
        for kw in RISK_STATUS_KEYWORDS_EN:
            if kw in combined_lower:
                return True, f"status:{kw}"

    return False, ""


def _resolve_input_path(explicit_input: Optional[str]) -> Optional[Path]:
    if explicit_input:
        p = Path(explicit_input).expanduser()
        return p if p.is_file() else None

    env_input = os.environ.get("HK_SMALLCAP_INPUT", "").strip()
    if env_input:
        p = Path(env_input).expanduser()
        if p.is_file():
            return p

    for candidate in DEFAULT_INPUT_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


def _extract_records_from_json(raw: Any) -> List[Dict[str, Any]]:
    data = raw
    if isinstance(data, dict):
        for key in ("candidates", "items", "stocks", "radar", "records", "tickers", "universe", "data"):
            val = data.get(key)
            if isinstance(val, (list, dict)):
                data = val
                break
        if isinstance(data, dict):
            for nested_key in ("candidates", "items", "stocks", "records"):
                val = data.get(nested_key)
                if isinstance(val, (list, dict)):
                    data = val
                    break

    records: List[Dict[str, Any]] = []
    if isinstance(data, dict):
        for raw_key, raw_val in data.items():
            if isinstance(raw_key, str) and raw_key.startswith("_"):
                continue
            if isinstance(raw_val, dict):
                rec = dict(raw_val)
                rec.setdefault("ticker", raw_key)
                records.append(rec)
            elif isinstance(raw_val, str):
                records.append({"ticker": raw_key, "name": raw_val})
            else:
                records.append({"ticker": raw_key})
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                records.append(dict(item))
            elif isinstance(item, str):
                records.append({"ticker": item})
    return records


def load_smallcap_records(input_path: Path) -> List[Dict[str, Any]]:
    """Load candidate records from either a JSON or CSV HKSmallCapRadar export."""
    suffix = input_path.suffix.lower()
    if suffix == ".csv":
        with input_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            return [dict(row) for row in reader if row]

    with input_path.open("r", encoding="utf-8-sig") as f:
        text = f.read().strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
        return _extract_records_from_json(parsed)
    except json.JSONDecodeError:
        # Fallback: try parsing as CSV if extension wasn't .csv
        with input_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            return [dict(row) for row in reader if row]


def _extract_code_and_meta(record: Dict[str, Any]) -> Tuple[Optional[str], Dict[str, Any]]:
    raw_code = None
    for k in ("ticker", "symbol", "code", "stock_code", "stockCode", "hk_code", "displayCode"):
        val = record.get(k)
        if val is not None and str(val).strip() != "":
            raw_code = val
            break
    norm = normalize_hk_ticker_4digit(raw_code)
    if not norm:
        return None, {}

    name = ""
    for k in ("name", "company", "stock_name", "stockName", "title"):
        cleaned = _clean_text(record.get(k))
        if cleaned:
            name = cleaned
            break

    sector = ""
    for k in ("sector", "industry", "category"):
        cleaned = _clean_text(record.get(k))
        if cleaned:
            sector = cleaned
            break

    stock_connect: Optional[bool] = None
    for k in ("stockConnect", "stock_connect", "southbound", "isStockConnect"):
        if k in record and record.get(k) is not None and str(record.get(k)).strip() != "":
            stock_connect = _parse_optional_bool(record.get(k))
            break

    raw_sl_pct = record.get("stopLossPct")
    if raw_sl_pct is None:
        raw_sl_pct = record.get("stop_loss_pct")
    raw_close = record.get("close")
    if raw_close is None:
        raw_close = record.get("price")
    raw_stop_loss = record.get("stopLoss")
    if raw_stop_loss is None:
        raw_stop_loss = record.get("stop_loss")
    safe_sl_pct = sanitize_stop_loss_pct(raw_pct=raw_sl_pct, close=raw_close, stop_loss=raw_stop_loss)

    meta: Dict[str, Any] = {
        "name": name or norm,
        "sector": sector or "細價股雷達",
        "stockConnect": bool(stock_connect) if stock_connect is not None else False,
    }
    if safe_sl_pct is not None:
        meta["stopLossPct"] = safe_sl_pct
    return norm, meta


def _load_existing_extra_universe(output_path: Path) -> Tuple[str, Dict[str, Dict[str, Any]]]:
    comment = DEFAULT_COMMENT
    existing: Dict[str, Dict[str, Any]] = {}
    if not output_path.is_file():
        return comment, existing

    try:
        raw = json.loads(output_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if isinstance(raw.get("_comment"), str) and raw["_comment"].strip():
                comment = raw["_comment"].strip()
            stocks = raw.get("stocks")
            if isinstance(stocks, dict):
                for raw_key, raw_val in stocks.items():
                    norm = normalize_hk_ticker_4digit(raw_key)
                    if not norm:
                        continue
                    if isinstance(raw_val, dict):
                        rec = dict(raw_val)
                        excluded, _ = is_excluded_record(rec)
                        if excluded:
                            continue
                        sc = _parse_optional_bool(rec.get("stockConnect"))
                        entry: Dict[str, Any] = {
                            "name": _clean_text(rec.get("name")) or norm,
                            "sector": _clean_text(rec.get("sector")) or "未分類",
                            "stockConnect": bool(sc) if sc is not None else False,
                        }
                        safe_sl_pct = sanitize_stop_loss_pct(
                            raw_pct=rec.get("stopLossPct") if "stopLossPct" in rec else rec.get("stop_loss_pct"),
                            close=rec.get("close"),
                            stop_loss=rec.get("stopLoss") if "stopLoss" in rec else rec.get("stop_loss"),
                        )
                        if safe_sl_pct is not None:
                            entry["stopLossPct"] = safe_sl_pct
                        existing[norm] = entry
                    elif isinstance(raw_val, str):
                        excluded, _ = is_excluded_record({"name": raw_val})
                        if excluded:
                            continue
                        existing[norm] = {
                            "name": _clean_text(raw_val) or norm,
                            "sector": "未分類",
                            "stockConnect": False,
                        }
    except Exception as exc:
        print(f"[sync_hk_smallcap_extra] 讀取既有 {output_path} 失敗，將以預設清單重建：{exc}", file=sys.stderr)
    return comment, existing


def sync_hk_smallcap_extra(
    input_path: Optional[str] = None,
    output_path: Optional[str] = None,
    max_items: int = 50,
) -> Dict[str, Any]:
    """Synchronize HKSmallCapRadar candidates into docs/data/hk_extra_universe.json."""
    resolved_input = _resolve_input_path(input_path)
    out_path = Path(output_path).expanduser() if output_path else DEFAULT_OUTPUT_PATH

    if resolved_input is None:
        return {
            "skipped": True,
            "reason": "input_not_found",
            "inputPath": input_path,
            "outputPath": str(out_path),
            "totalCount": 0,
            "addedCount": 0,
            "excludedCount": 0,
        }

    records = load_smallcap_records(resolved_input)
    comment, existing_stocks = _load_existing_extra_universe(out_path)
    cap = max(len(DEFAULT_PRESERVED_STOCKS), int(max_items))

    # 1. Always preserve core default stocks first (0992.HK, 1024.HK, 6618.HK)
    merged: Dict[str, Dict[str, Any]] = {
        sym: dict(meta) for sym, meta in DEFAULT_PRESERVED_STOCKS.items()
    }

    # 2. Preserve existing valid entries from current hk_extra_universe.json
    for sym, meta in existing_stocks.items():
        if sym in merged:
            continue
        if len(merged) >= cap:
            break
        merged[sym] = dict(meta)

    # 3. Merge & deduplicate new filtered HKSmallCapRadar records up to cap
    added_count = 0
    excluded_count = 0
    invalid_count = 0

    for rec in records:
        excluded, _ = is_excluded_record(rec)
        if excluded:
            excluded_count += 1
            evict_norm, _ = _extract_code_and_meta(rec)
            if evict_norm and evict_norm in merged and evict_norm not in DEFAULT_PRESERVED_STOCKS:
                del merged[evict_norm]
            continue
        norm, meta = _extract_code_and_meta(rec)
        if not norm:
            invalid_count += 1
            continue
        if norm in merged:
            # Keep existing entry deduplicated; enrich missing name only
            if merged[norm].get("name") == norm and meta.get("name") and meta["name"] != norm:
                merged[norm]["name"] = meta["name"]
            if "stopLossPct" in meta:
                merged[norm]["stopLossPct"] = meta["stopLossPct"]
            continue
        if len(merged) >= cap:
            continue
        merged[norm] = meta
        added_count += 1

    payload = {
        "_comment": comment,
        "_syncMeta": {
            "sourceFile": resolved_input.name,
            "syncedAtHKT": datetime.now(HKT).strftime("%Y-%m-%d %H:%M HKT"),
            "maxItems": cap,
            "totalCount": len(merged),
            "addedFromRadar": added_count,
            "excludedRiskCount": excluded_count,
        },
        "stocks": merged,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return {
        "skipped": False,
        "inputPath": str(resolved_input),
        "outputPath": str(out_path),
        "totalCount": len(merged),
        "addedCount": added_count,
        "excludedCount": excluded_count,
        "invalidCount": invalid_count,
    }


def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="將 HKSmallCapRadar 輸出（JSON/CSV）清洗去重並同步至 docs/data/hk_extra_universe.json",
    )
    parser.add_argument(
        "--input",
        type=str,
        default=None,
        help="HKSmallCapRadar 輸出檔路徑（JSON 或 CSV）；留空則自動搜尋常見相對路徑",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=str(DEFAULT_OUTPUT_PATH),
        help="輸出港股副池 JSON 路徑（預設 docs/data/hk_extra_universe.json）",
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=50,
        help="副池股票總上限（預設 50 隻，恆定保留 0992.HK、1024.HK、6618.HK）",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Optional[Iterable[str]] = None) -> int:
    args = parse_args(argv)
    try:
        res = sync_hk_smallcap_extra(
            input_path=args.input,
            output_path=args.output,
            max_items=args.max_items,
        )
    except Exception as exc:
        print(f"[sync_hk_smallcap_extra] 同步過程發生非致命錯誤，已安全略過：{exc}", file=sys.stderr)
        return 0

    if res.get("skipped"):
        print("[sync_hk_smallcap_extra] 未找到 HKSmallCapRadar 輸出檔，已安全略過同步（exit 0）。")
        return 0

    print(
        f"[sync_hk_smallcap_extra] 已同步 {res['inputPath']} -> {res['outputPath']} "
        f"（總數 {res['totalCount']} 隻｜新增 {res['addedCount']} 隻｜過濾風險/停牌 {res['excludedCount']} 隻）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
