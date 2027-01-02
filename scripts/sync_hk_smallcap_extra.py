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
    REPO_ROOT.parent / "HKSmallCapRadar" / "docs" / "data" / "latest.json",
    REPO_ROOT.parent / "HKSmallCapRadar" / "docs" / "data" / "hk_smallcap_data.json",
    REPO_ROOT.parent / "HKSmallCapRadar" / "docs" / "data" / "hk_smallcap_candidates.json",
    REPO_ROOT.parent / "HKSmallCapRadar" / "data" / "latest.json",
    REPO_ROOT.parent / "HKSmallCapRadar" / "data" / "hk_smallcap_data.json",
    REPO_ROOT.parent / "HKSmallCapRadar" / "output" / "hk_smallcap_data.json",
    REPO_ROOT.parent / "HKSmallCapRadar" / "docs" / "data" / "hk_smallcap_data.csv",
    REPO_ROOT.parent / "HKSmallCapRadar" / "data" / "hk_smallcap_data.csv",
    REPO_ROOT / "docs" / "data" / "hk_smallcap_data.json",
)

DEFAULT_MIN_TURNOVER_M = 2.0  # 保守預設 HK$200萬（缺數據時不誤殺）

VALID_CORP_ACTION_STATUSES = {
    "NORMAL",
    "DRIED_UP_LAUNCH",
    "HIGH_RISK_ONGOING",
    "FREQUENT_DILUTION",
    "EXCLUDE_SERIAL_DILUTER",
}

VALID_SDI_STATUSES = {
    "NONE",
    "INSIDER_BUYING",
    "INSIDER_SELLING",
}

CSV_CODE_HEADER_KEYS = {
    "ticker",
    "symbol",
    "code",
    "stock_code",
    "stockcode",
    "hk_code",
    "displaycode",
}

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


def _parse_bounded_float(
    val: Any,
    min_val: Optional[float] = None,
    max_val: Optional[float] = None,
    ndigits: int = 2,
) -> Optional[float]:
    num = _parse_finite_float(val)
    if num is None:
        return None
    if min_val is not None and num < min_val:
        return None
    if max_val is not None and num > max_val:
        return None
    return round(num, ndigits)


def _normalize_iso_date_str(val: Any) -> Optional[str]:
    text = _clean_text(val)
    if not text:
        return None
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if not m:
        return None
    try:
        dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None
    return dt.strftime("%Y-%m-%d")


def _normalize_corp_action_status(val: Any) -> Optional[str]:
    text = _clean_text(val).upper()
    if not text:
        return None
    if text in VALID_CORP_ACTION_STATUSES:
        return text
    if "DRIED" in text or "DRY" in text:
        return "DRIED_UP_LAUNCH"
    if "SERIAL" in text or "DILUTER" in text:
        return "EXCLUDE_SERIAL_DILUTER"
    if "FREQUENT" in text or "DILUT" in text:
        return "FREQUENT_DILUTION"
    if "ONGOING" in text or "HIGH_RISK" in text:
        return "HIGH_RISK_ONGOING"
    if text in {"CLEAN", "OK", "NONE"}:
        return "NORMAL"
    return None


def _normalize_sdi_status(val: Any) -> Optional[str]:
    if isinstance(val, str) and val.strip().upper() == "NONE":
        return "NONE"
    text = _clean_text(val).upper()
    if not text:
        return None
    if text in VALID_SDI_STATUSES:
        return text
    if "BUY" in text or "INCREASE" in text or "增持" in text:
        return "INSIDER_BUYING"
    if "SELL" in text or "REDUCE" in text or "減持" in text:
        return "INSIDER_SELLING"
    if text in {"NEUTRAL", "NO_CHANGE"}:
        return "NONE"
    return None


def _extract_turnover_m(record: Dict[str, Any]) -> Optional[float]:
    for key in ("turnover_m", "turnoverM", "avgTurnover20dM", "avg_turnover_20d_m"):
        if key in record:
            val = _parse_bounded_float(record.get(key), min_val=0.0, ndigits=2)
            if val is not None:
                return val
    for key in ("turnover", "avgTurnover20d", "avg_turnover_20d", "turnoverToday", "turnover_today"):
        if key in record:
            raw_hkd = _parse_finite_float(record.get(key))
            if raw_hkd is not None and raw_hkd >= 0.0:
                return round(raw_hkd / 1_000_000.0, 2)
    return None


def _extract_clean_tags(raw: Any) -> List[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: List[str] = []
    for item in raw:
        cleaned = _clean_text(item)
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def _extract_optional_radar_fields(record: Dict[str, Any]) -> Dict[str, Any]:
    """Extract optional CCASS / corporate-action / SDI / turnover fields with None fallback (no fabrication)."""
    out: Dict[str, Any] = {}

    top5 = None
    for k in ("ccassTop5Pct", "ccass_top5_pct", "top5_pct", "top5Pct"):
        if k in record:
            top5 = _parse_bounded_float(record.get(k), min_val=0.0, max_val=100.0, ndigits=2)
            if top5 is not None:
                break
    if top5 is not None:
        out["ccassTop5Pct"] = top5

    top10 = None
    for k in ("ccassTop10Pct", "ccass_top10_pct", "top10_pct", "top10Pct"):
        if k in record:
            top10 = _parse_bounded_float(record.get(k), min_val=0.0, max_val=100.0, ndigits=2)
            if top10 is not None:
                break
    if top10 is not None:
        out["ccassTop10Pct"] = top10

    delta5d = None
    for k in ("ccassTop5Delta5d", "ccass_top5_delta_5d", "top5_delta_5d", "top5Delta5d"):
        if k in record:
            delta5d = _parse_bounded_float(record.get(k), min_val=-100.0, max_val=100.0, ndigits=2)
            if delta5d is not None:
                break
    if delta5d is not None:
        out["ccassTop5Delta5d"] = delta5d

    corp_status = None
    for k in ("corpActionStatus", "corp_action_status"):
        if k in record:
            corp_status = _normalize_corp_action_status(record.get(k))
            if corp_status is not None:
                break
    if corp_status is not None:
        out["corpActionStatus"] = corp_status

    corp_summary = ""
    for k in ("corpActionSummary", "corp_action_summary"):
        if k in record:
            corp_summary = _clean_text(record.get(k))
            if corp_summary:
                break
    if corp_summary:
        out["corpActionSummary"] = corp_summary

    sdi_status = None
    for k in ("sdiStatus", "sdi_status"):
        if k in record:
            sdi_status = _normalize_sdi_status(record.get(k))
            if sdi_status is not None:
                break
    if sdi_status is not None:
        out["sdiStatus"] = sdi_status

    sdi_summary = ""
    for k in ("sdiSummary", "sdi_summary"):
        if k in record:
            sdi_summary = _clean_text(record.get(k))
            if sdi_summary:
                break
    if sdi_summary:
        out["sdiSummary"] = sdi_summary

    turnover_m = _extract_turnover_m(record)
    if turnover_m is not None:
        out["turnoverM"] = turnover_m

    prio = None
    for k in ("radarPriorityScore", "priority_score", "priorityScore"):
        if k in record:
            prio = _parse_bounded_float(record.get(k), min_val=0.0, max_val=100.0, ndigits=1)
            if prio is not None:
                break
    if prio is not None:
        out["radarPriorityScore"] = prio

    tags = _extract_clean_tags(record.get("radarTags") if "radarTags" in record else record.get("tags"))
    if tags:
        out["radarTags"] = tags

    return out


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

    corp_status = _normalize_corp_action_status(
        record.get("corp_action_status") if "corp_action_status" in record else record.get("corpActionStatus")
    )
    if corp_status == "EXCLUDE_SERIAL_DILUTER":
        return True, "corp_action:EXCLUDE_SERIAL_DILUTER"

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


def _extract_source_meta_from_json(raw: Any) -> Dict[str, Any]:
    meta: Dict[str, Any] = {}
    if not isinstance(raw, dict):
        return meta
    for k in ("scan_date", "scanDate", "trade_date", "tradeDate", "date"):
        d = _normalize_iso_date_str(raw.get(k))
        if d:
            meta["sourceScanDate"] = d
            break
    for k in ("updated_at", "updatedAt", "generatedAtHKT", "syncedAtHKT"):
        txt = _clean_text(raw.get(k))
        if txt:
            meta["sourceUpdatedAt"] = txt
            if "sourceScanDate" not in meta:
                d = _normalize_iso_date_str(txt)
                if d:
                    meta["sourceScanDate"] = d
            break
    nested_meta = raw.get("_syncMeta") or raw.get("meta")
    if isinstance(nested_meta, dict):
        if "sourceScanDate" not in meta:
            for k in ("sourceScanDate", "scan_date", "tradeDate", "trade_date", "syncedAtHKT"):
                d = _normalize_iso_date_str(nested_meta.get(k))
                if d:
                    meta["sourceScanDate"] = d
                    break
        if "sourceUpdatedAt" not in meta:
            for k in ("sourceUpdatedAt", "updated_at", "generatedAtHKT", "syncedAtHKT"):
                txt = _clean_text(nested_meta.get(k))
                if txt:
                    meta["sourceUpdatedAt"] = txt
                    break
    return meta


def _parse_csv_records_strict(input_path: Path) -> List[Dict[str, Any]]:
    with input_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        norm_headers = {str(h).strip().lower() for h in fieldnames if h is not None}
        if not (norm_headers & CSV_CODE_HEADER_KEYS):
            raise ValueError(f"CSV 缺少股票代碼欄位 ({fieldnames})")
        return [dict(row) for row in reader if row and any(str(v or "").strip() for v in row.values())]


def load_smallcap_payload(input_path: Path) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Load candidate records and source metadata from a JSON or CSV HKSmallCapRadar export.

    Raises ValueError on empty, corrupt JSON, or structurally invalid input so callers can
    safely preserve the existing secondary-pool file without overwriting it.
    """
    suffix = input_path.suffix.lower()
    if suffix == ".csv":
        return _parse_csv_records_strict(input_path), {}

    text = input_path.read_text(encoding="utf-8-sig").strip()
    if not text:
        raise ValueError(f"輸入檔為空：{input_path}")

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        if suffix == ".json":
            raise ValueError(f"JSON 格式損毀：{exc}") from exc
        return _parse_csv_records_strict(input_path), {}

    if not isinstance(parsed, (dict, list)):
        raise ValueError(f"JSON 頂層結構無效：{type(parsed).__name__}")

    records = _extract_records_from_json(parsed)
    source_meta = _extract_source_meta_from_json(parsed)
    return records, source_meta


def load_smallcap_records(input_path: Path) -> List[Dict[str, Any]]:
    """Load candidate records from either a JSON or CSV HKSmallCapRadar export."""
    records, _ = load_smallcap_payload(input_path)
    return records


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
    meta.update(_extract_optional_radar_fields(record))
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
                        entry.update(_extract_optional_radar_fields(rec))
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
    min_turnover_m: Optional[float] = DEFAULT_MIN_TURNOVER_M,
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
            "filteredLowTurnoverCount": 0,
        }

    try:
        records, source_meta = load_smallcap_payload(resolved_input)
    except Exception as exc:
        print(
            f"[sync_hk_smallcap_extra] 輸入檔 {resolved_input} 損毀或格式無效，保留既有 {out_path} 不覆寫：{exc}",
            file=sys.stderr,
        )
        return {
            "skipped": True,
            "reason": "corrupt_input",
            "error": str(exc),
            "inputPath": str(resolved_input),
            "outputPath": str(out_path),
            "totalCount": 0,
            "addedCount": 0,
            "excludedCount": 0,
            "filteredLowTurnoverCount": 0,
        }

    comment, existing_stocks = _load_existing_extra_universe(out_path)
    cap = max(len(DEFAULT_PRESERVED_STOCKS), int(max_items))
    turnover_floor_m = (
        float(min_turnover_m)
        if (min_turnover_m is not None and math.isfinite(float(min_turnover_m)) and float(min_turnover_m) > 0)
        else None
    )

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
    low_turnover_count = 0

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

        # 細價股流動性門檻（缺值時不誤殺，僅過濾明確低於門檻之低流動性假量股）
        rec_turnover_m = meta.get("turnoverM")
        if (
            turnover_floor_m is not None
            and norm not in DEFAULT_PRESERVED_STOCKS
            and isinstance(rec_turnover_m, (int, float))
            and not isinstance(rec_turnover_m, bool)
            and math.isfinite(rec_turnover_m)
            and rec_turnover_m < turnover_floor_m
        ):
            low_turnover_count += 1
            continue

        if norm in merged:
            # Keep existing entry deduplicated; enrich missing name & refresh radar metadata
            if merged[norm].get("name") == norm and meta.get("name") and meta["name"] != norm:
                merged[norm]["name"] = meta["name"]
            if "stopLossPct" in meta:
                merged[norm]["stopLossPct"] = meta["stopLossPct"]
            for opt_key in (
                "ccassTop5Pct",
                "ccassTop10Pct",
                "ccassTop5Delta5d",
                "corpActionStatus",
                "corpActionSummary",
                "sdiStatus",
                "sdiSummary",
                "turnoverM",
                "radarPriorityScore",
                "radarTags",
            ):
                if opt_key in meta:
                    merged[norm][opt_key] = meta[opt_key]
            continue
        if len(merged) >= cap:
            continue
        merged[norm] = meta
        added_count += 1

    sync_meta: Dict[str, Any] = {
        "sourceFile": resolved_input.name,
        "syncedAtHKT": datetime.now(HKT).strftime("%Y-%m-%d %H:%M HKT"),
        "maxItems": cap,
        "minTurnoverM": turnover_floor_m,
        "totalCount": len(merged),
        "addedFromRadar": added_count,
        "excludedRiskCount": excluded_count,
        "filteredLowTurnoverCount": low_turnover_count,
    }
    if source_meta.get("sourceScanDate"):
        sync_meta["sourceScanDate"] = source_meta["sourceScanDate"]
    if source_meta.get("sourceUpdatedAt"):
        sync_meta["sourceUpdatedAt"] = source_meta["sourceUpdatedAt"]

    payload = {
        "_comment": comment,
        "_syncMeta": sync_meta,
        "stocks": merged,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    tmp_path = out_path.with_name(f".{out_path.name}.tmp.{os.getpid()}")
    try:
        tmp_path.write_text(serialized, encoding="utf-8")
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return {
        "skipped": False,
        "inputPath": str(resolved_input),
        "outputPath": str(out_path),
        "sourceScanDate": sync_meta.get("sourceScanDate"),
        "totalCount": len(merged),
        "addedCount": added_count,
        "excludedCount": excluded_count,
        "filteredLowTurnoverCount": low_turnover_count,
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
        help="HKSmallCapRadar 輸出檔路徑（JSON 或 CSV）；留空則自動搜尋常見相對路徑（優先 latest.json）",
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
    parser.add_argument(
        "--min-turnover-m",
        type=float,
        default=DEFAULT_MIN_TURNOVER_M,
        help="港股細價股最小成交額門檻（百萬港元，預設 2.0；設 0 停用；缺值不誤殺）",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Optional[Iterable[str]] = None) -> int:
    args = parse_args(argv)
    try:
        res = sync_hk_smallcap_extra(
            input_path=args.input,
            output_path=args.output,
            max_items=args.max_items,
            min_turnover_m=args.min_turnover_m,
        )
    except Exception as exc:
        print(f"[sync_hk_smallcap_extra] 同步過程發生非致命錯誤，已安全略過：{exc}", file=sys.stderr)
        return 0

    if res.get("skipped"):
        reason = res.get("reason") or "unknown"
        if reason == "corrupt_input":
            print("[sync_hk_smallcap_extra] 來源檔案損毀或無法解析，已保留既有副池檔案（exit 0）。")
        else:
            print("[sync_hk_smallcap_extra] 未找到 HKSmallCapRadar 輸出檔，已安全略過同步（exit 0）。")
        return 0

    print(
        f"[sync_hk_smallcap_extra] 已同步 {res['inputPath']} -> {res['outputPath']} "
        f"（總數 {res['totalCount']} 隻｜新增 {res['addedCount']} 隻｜過濾風險/停牌 {res['excludedCount']} 隻｜過濾低流動性 {res['filteredLowTurnoverCount']} 隻）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
