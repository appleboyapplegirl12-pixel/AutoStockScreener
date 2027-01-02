"""Pre-kickoff starting XI lineup fetcher & post-lineup probability/EV recomputation engine.

Workflow:
1. Preserves each fixture's `pre_lineup` baseline (probabilities, xG, best EV, is_parlay_anchor, odds).
2. For matches kicking off within the configured pre-kickoff window (default 90 min before to 15 min after):
   - Fetches official starting XI rosters from ESPN public soccer summary API (zero API key).
   - Fetches latest HKJC Football GraphQL odds (HAD / HIL / HDC / CHL) via `hkjc_odds_fetcher`.
   - If both teams have confirmed 11 starters -> computes conservative tactical/absence xG delta,
     recalculates Dixon-Coles score matrix, re-blends 50/50 with de-vigged latest HKJC odds,
     re-evaluates all risk guardrails & `is_parlay_anchor`, and writes `post_lineup` + `diff`.
   - If official starting XI is unavailable -> marks `LINEUP_UNCONFIRMED` and retains `pre_lineup` baseline.
3. Computes a semantic content hash (ignoring volatile timestamps) so CI/CD only commits and
   redeploys GitHub Pages when lineups, odds, probabilities, EV%, or anchor flags actually changed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config import DEFAULT_SETTINGS, LEAGUES
from hkjc_odds_fetcher import (
    HKJCFootballClient,
    detect_gender,
    extract_hkjc_fixture_odds,
    resolve_hkjc_team_name,
)
from risk_controls import (
    assess_match_risk,
    enrich_market_risk,
    evaluate_parlay_anchor,
    select_best_value_bet,
)

try:
    import requests
except Exception:  # pragma: no cover - stdlib fallback for local test envs without requests
    requests = None  # type: ignore[assignment]

import urllib.error
import urllib.request

HKT = timezone(timedelta(hours=8))

ESPN_SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/scoreboard"
ESPN_SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/{slug}/summary"
SOFASCORE_EVENTS_URL = "https://api.sofascore.com/api/v1/sport/football/scheduled-events/{date_iso}"
SOFASCORE_LINEUPS_URL = "https://api.sofascore.com/api/v1/event/{event_id}/lineups"
FOTMOB_MATCHES_URL = "https://www.fotmob.com/api/matches?date={date_ymd}"
FOTMOB_DETAILS_URL = "https://www.fotmob.com/api/matchDetails?matchId={match_id}"

FALLBACK_HTTP_TIMEOUT_SEC = 5.0
FALLBACK_BREAKER_THRESHOLD = 2

_YOUTH_RESERVE_RE = re.compile(
    r"(青年|預備組|後備|\b(?:u-?1[7-9]|u-?2[0-3]|youth|reserves?|b\s*team)\b)",
    re.IGNORECASE,
)

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}


def is_lineup_fallback_enabled(explicit: bool | None = None) -> bool:
    """Gray-launch switch for keyless public JSON lineup fallbacks (default OFF = 0)."""
    if explicit is not None:
        return bool(explicit)
    raw = os.environ.get("LINEUP_FALLBACK_ENABLED", "0").strip().lower()
    return raw in ("1", "true", "yes", "on")


# ---------------------------------------------------------------------------
# 1. Fixture Keying, Kickoff Window & Pre-Lineup Baseline Helpers
# ---------------------------------------------------------------------------
def make_fixture_key(item: Mapping[str, Any]) -> str:
    an = item.get("analysis") or {}
    home = str(an.get("home_team") or item.get("home_team") or "").strip()
    away = str(an.get("away_team") or item.get("away_team") or "").strip()
    lg = str(item.get("league") or an.get("league") or "").strip()
    dt = str(item.get("date") or "").strip()[:10]
    return f"{lg}|{dt}|{home}|{away}"


def parse_kickoff_hkt(date_str: str, time_str: str) -> datetime | None:
    d = str(date_str or "").strip()[:10]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
        return None
    t = str(time_str or "").strip()
    if not re.match(r"^\d{2}:\d{2}", t):
        return None
    try:
        dt = datetime.strptime(f"{d} {t[:5]}", "%Y-%m-%d %H:%M")
        return dt.replace(tzinfo=HKT)
    except ValueError:
        return None


def is_within_lineup_window(
    date_str: str,
    time_str: str,
    now_hkt: datetime,
    minutes_before: int = 90,
    minutes_after: int = 15,
) -> bool:
    ko = parse_kickoff_hkt(date_str, time_str)
    if ko is None:
        return False
    delta_min = (ko - now_hkt).total_seconds() / 60.0
    return -minutes_after <= delta_min <= minutes_before


def _compact_best_bet(bv: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not bv:
        return None
    return {
        "market": bv.get("market"),
        "selection": bv.get("selection"),
        "label": bv.get("label"),
        "book_odds": bv.get("book_odds"),
        "model_prob": bv.get("model_prob"),
        "ev": bv.get("ev"),
        "kelly_pct": bv.get("kelly_pct"),
    }


def build_stage_record(item: Mapping[str, Any], timestamp_hkt: str) -> dict[str, Any]:
    """Capture a compact pre_lineup or post_lineup snapshot of probabilities, xG, EV & anchor."""
    an = item.get("analysis") or {}
    probs = an.get("ensemble") or an.get("probabilities") or {}
    goals = an.get("goals") or {}
    odds = item.get("odds") or {}
    return {
        "probs": {
            "H": round(float(probs.get("H", 0.0)), 4),
            "D": round(float(probs.get("D", 0.0)), 4),
            "A": round(float(probs.get("A", 0.0)), 4),
        },
        "xg_home": round(float(goals.get("xg_home", 0.0)), 2),
        "xg_away": round(float(goals.get("xg_away", 0.0)), 2),
        "over_25": round(float(goals.get("over_25", 0.0)), 4),
        "best_value_bet": _compact_best_bet(an.get("best_value_bet")),
        "is_parlay_anchor": bool(an.get("is_parlay_anchor", False)),
        "odds": {
            "H": odds.get("H"),
            "D": odds.get("D"),
            "A": odds.get("A"),
            "O25": odds.get("O25"),
            "U25": odds.get("U25"),
            "AH_LINE": odds.get("AH_LINE"),
            "AHH": odds.get("AHH"),
            "AHA": odds.get("AHA"),
            "HT_H": odds.get("HT_H"),
            "HT_D": odds.get("HT_D"),
            "HT_A": odds.get("HT_A"),
            "HT_OU_LINE": odds.get("HT_OU_LINE"),
            "HT_O": odds.get("HT_O"),
            "HT_U": odds.get("HT_U"),
        },
        "captured_at_hkt": timestamp_hkt,
    }


def ensure_pre_lineup_baseline(item: dict[str, Any], timestamp_hkt: str) -> dict[str, Any]:
    """Ensure `item['lineup_meta']['pre_lineup']` exists and is never overwritten once recorded."""
    lm = item.get("lineup_meta")
    if not isinstance(lm, dict):
        lm = {}
    if not isinstance(lm.get("pre_lineup"), dict):
        lm["pre_lineup"] = build_stage_record(item, timestamp_hkt)
    lm.setdefault("status", "PRE_LINEUP")
    lm.setdefault("source", None)
    lm.setdefault("updated_at_hkt", timestamp_hkt)
    lm.setdefault("home_formation", None)
    lm.setdefault("away_formation", None)
    lm.setdefault("home_starters", [])
    lm.setdefault("away_starters", [])
    lm.setdefault("home_missing_count", 0)
    lm.setdefault("away_missing_count", 0)
    lm.setdefault("summary_zh", "賽前初版模型基準（開波前約 60 分鐘自動抓取正選名單）")
    lm.setdefault("post_lineup", None)
    lm.setdefault("diff", None)
    item["lineup_meta"] = lm
    return lm


def compute_lineup_diff(pre: Mapping[str, Any], post: Mapping[str, Any]) -> dict[str, Any]:
    pre_p = pre.get("probs") or {}
    post_p = post.get("probs") or {}
    pre_bv = pre.get("best_value_bet") or {}
    post_bv = post.get("best_value_bet") or {}

    pre_ev = pre_bv.get("ev")
    post_ev = post_bv.get("ev")
    ev_delta = (
        round(float(post_ev) - float(pre_ev), 4)
        if (pre_ev is not None and post_ev is not None)
        else (round(float(post_ev), 4) if post_ev is not None else None)
    )
    return {
        "prob_h_delta": round(float(post_p.get("H", 0.0)) - float(pre_p.get("H", 0.0)), 4),
        "prob_d_delta": round(float(post_p.get("D", 0.0)) - float(pre_p.get("D", 0.0)), 4),
        "prob_a_delta": round(float(post_p.get("A", 0.0)) - float(pre_p.get("A", 0.0)), 4),
        "xg_home_delta": round(float(post.get("xg_home", 0.0)) - float(pre.get("xg_home", 0.0)), 2),
        "xg_away_delta": round(float(post.get("xg_away", 0.0)) - float(pre.get("xg_away", 0.0)), 2),
        "best_ev_delta": ev_delta,
        "pre_label": pre_bv.get("label"),
        "post_label": post_bv.get("label"),
        "pre_ev": pre_ev,
        "post_ev": post_ev,
        "pre_anchor": bool(pre.get("is_parlay_anchor", False)),
        "post_anchor": bool(post.get("is_parlay_anchor", False)),
        "anchor_changed": bool(pre.get("is_parlay_anchor", False)) != bool(post.get("is_parlay_anchor", False)),
    }


# ---------------------------------------------------------------------------
# 2. ESPN Public Starting XI Lineup Parsing & Tactical/Injury Adjustment
# ---------------------------------------------------------------------------
def _fold_name(name: str) -> str:
    s = unicodedata.normalize("NFKD", str(name or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = re.sub(r"\b(fc|afc|cf|sc|ac|as|ss|ssc|ud|cd|rcd|vfb|vfl|tsg|sv)\b", " ", s)
    s = re.sub(r"\bmanchester\b", "man", s)
    s = re.sub(r"\bunited\b", "utd", s)
    s = re.sub(r"\bwolverhampton(\s+wanderers)?\b", "wolves", s)
    s = re.sub(r"\bnottingham\b", "nottm", s)
    s = re.sub(r"\btottenham(\s+hotspur)?\b", "spurs", s)
    s = re.sub(r"\b(atletico|athletic)\b", "ath", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _teams_match(canon: str, candidate: str, expected_gender: str = "male") -> bool:
    """Match canonical team name against external feed name with strict gender hard-isolation."""
    if not canon or not candidate:
        return False
    # Hard-block any female team/competition name from matching senior men's teams
    cand_gender = detect_gender(candidate)
    canon_gender = detect_gender(canon)
    if expected_gender != "female" and (cand_gender == "female" or canon_gender == "female"):
        return False
    if expected_gender == "female" and cand_gender == "male":
        return False
    if expected_gender == "male" and _YOUTH_RESERVE_RE.search(str(candidate)):
        return False

    a, b = _fold_name(canon), _fold_name(candidate)
    if not a or not b:
        return False
    if a == b:
        return True
    # Avoid city-rival collisions (e.g. 'sydney' inside 'western sydney wanderers')
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if len(shorter) >= 4 and shorter in longer:
        if "western sydney" in longer and "western sydney" not in shorter:
            return False
        if ("man utd" in longer and "man city" in shorter) or ("man city" in longer and "man utd" in shorter):
            return False
        # Require whole-word boundary containment
        if re.search(rf"\b{re.escape(shorter)}\b", longer):
            return True
    return False


def _http_get_json_status(
    url: str,
    timeout: float = 12.0,
    extra_headers: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any] | None, int | None, str | None]:
    """Single-attempt HTTP GET returning (json_payload, http_status, error_kind)."""
    headers = dict(HTTP_HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    try:
        if requests is not None:
            resp = requests.get(url, headers=headers, timeout=timeout)
            if resp.status_code != 200:
                return None, int(resp.status_code), f"http_{resp.status_code}"
            return resp.json(), 200, None
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            if status != 200:
                return None, status, f"http_{status}"
            return json.loads(resp.read().decode("utf-8")), 200, None
    except urllib.error.HTTPError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        return None, code or None, f"http_{code}" if code else "http_error"
    except TimeoutError:
        return None, None, "timeout"
    except Exception as exc:
        msg = str(exc).lower()
        if "timed out" in msg or "timeout" in msg:
            return None, None, "timeout"
        return None, None, "network_error"


def _http_get_json(url: str, timeout: float = 12.0) -> dict[str, Any] | None:
    payload, _, _ = _http_get_json_status(url, timeout=timeout)
    return payload


def parse_espn_summary_lineup(summary_json: Mapping[str, Any]) -> dict[str, Any]:
    """Parse ESPN soccer summary JSON into confirmed starting XIs, formations & absences."""
    rosters = summary_json.get("rosters") or []
    home_info: dict[str, Any] = {"formation": None, "starters": [], "missing": 0}
    away_info: dict[str, Any] = {"formation": None, "starters": [], "missing": 0}

    for team_r in rosters:
        if not isinstance(team_r, dict):
            continue
        side = str(team_r.get("homeAway") or "").lower()
        target = home_info if side == "home" else (away_info if side == "away" else None)
        if target is None:
            continue
        target["formation"] = team_r.get("formation") or None
        starters: list[str] = []
        for entry in team_r.get("roster") or []:
            if not isinstance(entry, dict):
                continue
            if entry.get("starter") is True:
                ath = entry.get("athlete") or {}
                nm = str(ath.get("shortName") or ath.get("displayName") or "").strip()
                if nm:
                    starters.append(nm)
        target["starters"] = starters

    # Parse injuries/absences if present on summary payload
    injuries = summary_json.get("injuries") or []
    header_comps = ((summary_json.get("header") or {}).get("competitions") or [{}])[0].get("competitors") or []
    home_team_id = next((str((c.get("team") or {}).get("id") or "") for c in header_comps if c.get("homeAway") == "home"), "")
    away_team_id = next((str((c.get("team") or {}).get("id") or "") for c in header_comps if c.get("homeAway") == "away"), "")

    for inj_grp in injuries:
        if not isinstance(inj_grp, dict):
            continue
        tid = str((inj_grp.get("team") or {}).get("id") or "")
        out_cnt = 0
        for item in inj_grp.get("injuries") or []:
            if not isinstance(item, dict):
                continue
            st = str(item.get("status") or "").lower()
            if any(k in st for k in ("out", "suspend", "doubt", "injur")):
                out_cnt += 1
        if tid and tid == home_team_id:
            home_info["missing"] = out_cnt
        elif tid and tid == away_team_id:
            away_info["missing"] = out_cnt

    confirmed = len(home_info["starters"]) >= 11 and len(away_info["starters"]) >= 11
    return {
        "confirmed": confirmed,
        "home_formation": home_info["formation"],
        "away_formation": away_info["formation"],
        "home_starters": home_info["starters"][:11],
        "away_starters": away_info["starters"][:11],
        "home_missing_count": int(home_info["missing"]),
        "away_missing_count": int(away_info["missing"]),
    }


def _formation_profile(formation: str | None) -> tuple[int, int]:
    """Return (defenders, forwards) from formation string like '4-3-3' or '5-4-1'."""
    if not formation:
        return 4, 2
    nums = [int(x) for x in re.findall(r"\d+", str(formation))]
    if len(nums) < 2:
        return 4, 2
    return nums[0], nums[-1]


def evaluate_lineup_xg_adjustment(lineup: Mapping[str, Any]) -> dict[str, Any]:
    """Compute conservative, calibrated xG shifts from confirmed formations & injury counts."""
    if not lineup.get("confirmed"):
        return {
            "status": "LINEUP_UNCONFIRMED",
            "delta_xg_home": 0.0,
            "delta_xg_away": 0.0,
            "summary_zh": "正選名單尚未公布（LINEUP_UNCONFIRMED），暫沿用賽前初版模型",
        }

    h_def, h_fwd = _formation_profile(lineup.get("home_formation"))
    a_def, a_fwd = _formation_profile(lineup.get("away_formation"))
    h_miss = int(lineup.get("home_missing_count") or 0)
    a_miss = int(lineup.get("away_missing_count") or 0)

    # Tactical formation nudge (small & bounded)
    dx_h = 0.0
    dx_a = 0.0
    if h_fwd >= 3:
        dx_h += 0.05
    elif h_def >= 5:
        dx_h -= 0.06
        dx_a -= 0.04
    if a_fwd >= 3:
        dx_a += 0.05
    elif a_def >= 5:
        dx_a -= 0.06
        dx_h -= 0.04

    # Absence / injury depth impact (noticeable at 2+ outs, capped tightly)
    if h_miss >= 2:
        dx_h -= min(0.14, 0.035 * (h_miss - 1))
        dx_a += min(0.08, 0.02 * (h_miss - 1))
    if a_miss >= 2:
        dx_a -= min(0.14, 0.035 * (a_miss - 1))
        dx_h += min(0.08, 0.02 * (a_miss - 1))

    dx_h = round(max(-0.22, min(0.22, dx_h)), 3)
    dx_a = round(max(-0.22, min(0.22, dx_a)), 3)

    hf = lineup.get("home_formation") or "11正選"
    af = lineup.get("away_formation") or "11正選"
    miss_note = f"｜缺陣 主{h_miss}／客{a_miss}" if (h_miss or a_miss) else ""
    return {
        "status": "LINEUP_CONFIRMED",
        "delta_xg_home": dx_h,
        "delta_xg_away": dx_a,
        "summary_zh": f"已確認正選：主 {hf} vs 客 {af}{miss_note}",
    }


def fetch_espn_lineup_for_fixture(
    league: str,
    date_str: str,
    home_team: str,
    away_team: str,
    scoreboard_cache: dict[tuple[str, str], list[dict[str, Any]]],
    http_get_fn: Callable[[str], dict[str, Any] | None] = _http_get_json,
) -> dict[str, Any]:
    """Resolve ESPN event_id from scoreboard and fetch official starting XI summary."""
    slug = (LEAGUES.get(league) or {}).get("espn_slug")
    if not slug:
        return {"confirmed": False}

    # Check both exact HKT date and previous UTC calendar date (for early HKT kickoffs)
    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d").date()
        date_keys = [dt.strftime("%Y%m%d"), (dt - timedelta(days=1)).strftime("%Y%m%d")]
    except ValueError:
        return {"confirmed": False}

    event_id: str | None = None
    for dkey in date_keys:
        ckey = (slug, dkey)
        if ckey not in scoreboard_cache:
            sb = http_get_fn(f"{ESPN_SCOREBOARD_URL.format(slug=slug)}?dates={dkey}&limit=100")
            scoreboard_cache[ckey] = list((sb or {}).get("events") or [])
        for ev in scoreboard_cache[ckey]:
            ev_name = str(ev.get("name") or ev.get("shortName") or "")
            if detect_gender(ev_name) == "female":
                continue
            comps = ev.get("competitions") or []
            if not comps:
                continue
            competitors = comps[0].get("competitors") or []
            h_name = a_name = ""
            for c in competitors:
                tn = (c.get("team") or {}).get("displayName") or (c.get("team") or {}).get("shortDisplayName") or ""
                if c.get("homeAway") == "home":
                    h_name = tn
                elif c.get("homeAway") == "away":
                    a_name = tn
            if detect_gender(h_name, a_name) == "female":
                continue
            if _teams_match(home_team, h_name, expected_gender="male") and _teams_match(away_team, a_name, expected_gender="male"):
                event_id = str(ev.get("id") or "")
                break
        if event_id:
            break

    if not event_id:
        return {"confirmed": False, "source": None}

    summary = http_get_fn(f"{ESPN_SUMMARY_URL.format(slug=slug)}?event={event_id}")
    if not summary:
        return {"confirmed": False, "source": None}
    parsed = parse_espn_summary_lineup(summary)
    parsed["espn_event_id"] = event_id
    parsed["source"] = "espn" if parsed.get("confirmed") else None
    return parsed


# ---------------------------------------------------------------------------
# 2B. Gray-Launch Keyless Public JSON Fallbacks (SofaScore / FotMob) + Circuit Breaker
# ---------------------------------------------------------------------------
class FallbackCircuitBreaker:
    """Zero-retry per-provider circuit breaker (trips after >=2 consecutive 403/timeout failures)."""

    def __init__(self, threshold: int = FALLBACK_BREAKER_THRESHOLD) -> None:
        self.threshold = max(1, int(threshold))
        self.stats: dict[str, dict[str, Any]] = {}

    def _slot(self, provider: str) -> dict[str, Any]:
        if provider not in self.stats:
            self.stats[provider] = {
                "attempts": 0,
                "consecutive_failures": 0,
                "http_403": 0,
                "timeouts": 0,
                "other_errors": 0,
                "hits": 0,
                "rejected_predicted": 0,
                "rejected_gender": 0,
                "tripped": False,
                "elapsed_ms": 0.0,
            }
        return self.stats[provider]

    def is_open(self, provider: str) -> bool:
        return bool(self._slot(provider)["tripped"])

    def record_success(self, provider: str, elapsed_ms: float = 0.0) -> None:
        st = self._slot(provider)
        st["attempts"] += 1
        st["consecutive_failures"] = 0
        st["elapsed_ms"] = round(st["elapsed_ms"] + elapsed_ms, 1)

    def record_failure(self, provider: str, status_code: int | None, err_kind: str | None, elapsed_ms: float = 0.0) -> None:
        st = self._slot(provider)
        st["attempts"] += 1
        st["elapsed_ms"] = round(st["elapsed_ms"] + elapsed_ms, 1)
        is_breaker_err = (
            status_code in (403, 429)
            or err_kind in ("http_403", "http_429", "timeout", "network_error")
        )
        if status_code == 403 or err_kind == "http_403":
            st["http_403"] += 1
        elif err_kind == "timeout":
            st["timeouts"] += 1
        else:
            st["other_errors"] += 1

        if is_breaker_err:
            st["consecutive_failures"] += 1
            if st["consecutive_failures"] >= self.threshold:
                st["tripped"] = True

    def record_hit(self, provider: str) -> None:
        self._slot(provider)["hits"] += 1

    def record_rejection(self, provider: str, reason: str) -> None:
        st = self._slot(provider)
        if reason == "gender_mismatch":
            st["rejected_gender"] += 1
        elif reason == "predicted_or_unconfirmed":
            st["rejected_predicted"] += 1


def _extract_fotmob_starters(team_obj: Mapping[str, Any] | None) -> list[str]:
    """Extract starting XI player names from FotMob team lineup (flat list or formation rows)."""
    if not isinstance(team_obj, Mapping):
        return []
    raw_list = team_obj.get("startingLineup") or team_obj.get("starters") or team_obj.get("players") or []
    starters: list[str] = []
    for entry in raw_list:
        if isinstance(entry, list):
            for sub in entry:
                if isinstance(sub, Mapping):
                    nm = str(sub.get("name") or sub.get("fullName") or (sub.get("name") or "")).strip()
                    if isinstance(sub.get("name"), Mapping):
                        nm = str(sub["name"].get("fullName") or sub["name"].get("lastName") or "").strip()
                    if nm:
                        starters.append(nm)
        elif isinstance(entry, Mapping):
            raw_nm = entry.get("name")
            if isinstance(raw_nm, Mapping):
                nm = str(raw_nm.get("fullName") or raw_nm.get("lastName") or "").strip()
            else:
                nm = str(raw_nm or entry.get("fullName") or "").strip()
            if nm:
                starters.append(nm)
    return starters


def parse_sofascore_lineup(
    lineups_json: Mapping[str, Any] | None,
    event_meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse SofaScore `/api/v1/event/{id}/lineups` payload with strict official & gender guards."""
    if not isinstance(lineups_json, Mapping):
        return {"confirmed": False, "source": None, "rejected_reason": "empty"}

    meta = event_meta or {}
    tourn_obj = meta.get("tournament") or {}
    home_meta = meta.get("homeTeam") or {}
    away_meta = meta.get("awayTeam") or {}
    if (
        str(home_meta.get("gender") or "").upper() == "F"
        or str(away_meta.get("gender") or "").upper() == "F"
        or detect_gender(
            tourn_obj.get("name"),
            tourn_obj.get("slug"),
            (tourn_obj.get("category") or {}).get("name"),
            home_meta.get("name"),
            away_meta.get("name"),
        ) == "female"
    ):
        return {"confirmed": False, "source": None, "rejected_reason": "gender_mismatch"}

    # Strict anti-Predicted-XI guard: root `confirmed` MUST be boolean True
    if lineups_json.get("confirmed") is not True:
        return {"confirmed": False, "source": None, "rejected_reason": "predicted_or_unconfirmed"}

    home_obj = lineups_json.get("home") or {}
    away_obj = lineups_json.get("away") or {}

    def _extract_side(side_obj: Mapping[str, Any]) -> tuple[str | None, list[str], int]:
        form = side_obj.get("formation") or None
        starters: list[str] = []
        for entry in side_obj.get("players") or []:
            if not isinstance(entry, Mapping):
                continue
            if entry.get("substitute") is True:
                continue
            p_obj = entry.get("player") or {}
            nm = str(p_obj.get("shortName") or p_obj.get("name") or "").strip()
            if nm:
                starters.append(nm)
        missing = len(side_obj.get("missingPlayers") or [])
        return (str(form) if form else None), starters, int(missing)

    h_form, h_starters, h_miss = _extract_side(home_obj)
    a_form, a_starters, a_miss = _extract_side(away_obj)
    if len(h_starters) < 11 or len(a_starters) < 11:
        return {"confirmed": False, "source": None, "rejected_reason": "incomplete_xi"}

    return {
        "confirmed": True,
        "source": "sofascore",
        "home_formation": h_form,
        "away_formation": a_form,
        "home_starters": h_starters[:11],
        "away_starters": a_starters[:11],
        "home_missing_count": h_miss,
        "away_missing_count": a_miss,
    }


def parse_fotmob_lineup(
    details_json: Mapping[str, Any] | None,
    match_meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse FotMob `/api/matchDetails?matchId=` payload with strict official & gender guards."""
    if not isinstance(details_json, Mapping):
        return {"confirmed": False, "source": None, "rejected_reason": "empty"}

    general = details_json.get("general") or {}
    meta = match_meta or {}
    if (
        detect_gender(
            meta.get("league_name"),
            meta.get("home_name"),
            meta.get("away_name"),
            general.get("leagueName"),
            (general.get("homeTeam") or {}).get("name"),
            (general.get("awayTeam") or {}).get("name"),
        ) == "female"
    ):
        return {"confirmed": False, "source": None, "rejected_reason": "gender_mismatch"}

    content = details_json.get("content") or {}
    lineup_obj = content.get("lineup") or {}
    if not isinstance(lineup_obj, Mapping):
        return {"confirmed": False, "source": None, "rejected_reason": "empty"}

    # Strict anti-Predicted-XI guard: `confirmed` MUST be True and lineupType != 'predicted'
    ltype = str(lineup_obj.get("lineupType") or "").strip().lower()
    if lineup_obj.get("confirmed") is not True or "predict" in ltype:
        return {"confirmed": False, "source": None, "rejected_reason": "predicted_or_unconfirmed"}

    home_obj = lineup_obj.get("homeTeam")
    away_obj = lineup_obj.get("awayTeam")
    if (home_obj is None or away_obj is None) and isinstance(lineup_obj.get("lineup"), list) and len(lineup_obj["lineup"]) >= 2:
        home_obj = lineup_obj["lineup"][0]
        away_obj = lineup_obj["lineup"][1]

    if not isinstance(home_obj, Mapping) or not isinstance(away_obj, Mapping):
        return {"confirmed": False, "source": None, "rejected_reason": "incomplete_xi"}

    h_starters = _extract_fotmob_starters(home_obj)
    a_starters = _extract_fotmob_starters(away_obj)
    if len(h_starters) < 11 or len(a_starters) < 11:
        return {"confirmed": False, "source": None, "rejected_reason": "incomplete_xi"}

    h_miss = len(home_obj.get("unavailable") or [])
    a_miss = len(away_obj.get("unavailable") or [])
    return {
        "confirmed": True,
        "source": "fotmob",
        "home_formation": str(home_obj.get("formation")) if home_obj.get("formation") else None,
        "away_formation": str(away_obj.get("formation")) if away_obj.get("formation") else None,
        "home_starters": h_starters[:11],
        "away_starters": a_starters[:11],
        "home_missing_count": int(h_miss),
        "away_missing_count": int(a_miss),
    }


def _fetch_provider_json_guarded(
    provider: str,
    url: str,
    breaker: FallbackCircuitBreaker,
    http_status_fn: Callable[[str, float, Mapping[str, str] | None], tuple[dict[str, Any] | None, int | None, str | None]] = _http_get_json_status,
    extra_headers: Mapping[str, str] | None = None,
    timeout: float = FALLBACK_HTTP_TIMEOUT_SEC,
) -> dict[str, Any] | None:
    if breaker.is_open(provider):
        return None
    t0 = time.monotonic()
    payload, status_code, err_kind = http_status_fn(url, min(float(timeout), FALLBACK_HTTP_TIMEOUT_SEC), extra_headers)
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    if payload is not None and status_code == 200:
        breaker.record_success(provider, elapsed_ms=elapsed_ms)
        return payload
    breaker.record_failure(provider, status_code=status_code, err_kind=err_kind, elapsed_ms=elapsed_ms)
    return None


def fetch_sofascore_lineup_for_fixture(
    date_str: str,
    home_team: str,
    away_team: str,
    breaker: FallbackCircuitBreaker,
    events_cache: dict[str, list[dict[str, Any]]],
    http_status_fn: Callable[..., tuple[dict[str, Any] | None, int | None, str | None]] = _http_get_json_status,
) -> dict[str, Any]:
    """Fetch official confirmed starting XI from SofaScore keyless JSON with breaker & gender guard."""
    if breaker.is_open("sofascore"):
        return {"confirmed": False, "source": None, "rejected_reason": "circuit_open"}
    if detect_gender(home_team, away_team) == "female":
        breaker.record_rejection("sofascore", "gender_mismatch")
        return {"confirmed": False, "source": None, "rejected_reason": "gender_mismatch"}

    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d").date()
        date_keys = [dt.strftime("%Y-%m-%d"), (dt - timedelta(days=1)).strftime("%Y-%m-%d")]
    except ValueError:
        return {"confirmed": False, "source": None}

    matched_ev: dict[str, Any] | None = None
    for dkey in date_keys:
        if dkey not in events_cache:
            if breaker.is_open("sofascore"):
                break
            body = _fetch_provider_json_guarded(
                "sofascore",
                SOFASCORE_EVENTS_URL.format(date_iso=dkey),
                breaker=breaker,
                http_status_fn=http_status_fn,
                extra_headers={"Origin": "https://www.sofascore.com", "Referer": "https://www.sofascore.com/"},
            )
            events_cache[dkey] = list((body or {}).get("events") or [])
        for ev in events_cache[dkey]:
            if not isinstance(ev, dict):
                continue
            tourn = ev.get("tournament") or {}
            h_obj = ev.get("homeTeam") or {}
            a_obj = ev.get("awayTeam") or {}
            if (
                str(h_obj.get("gender") or "").upper() == "F"
                or str(a_obj.get("gender") or "").upper() == "F"
                or detect_gender(tourn.get("name"), (tourn.get("category") or {}).get("name"), h_obj.get("name"), a_obj.get("name")) == "female"
            ):
                continue
            if _teams_match(home_team, str(h_obj.get("name") or ""), expected_gender="male") and _teams_match(
                away_team, str(a_obj.get("name") or ""), expected_gender="male"
            ):
                matched_ev = ev
                break
        if matched_ev:
            break

    if not matched_ev or not matched_ev.get("id"):
        return {"confirmed": False, "source": None}

    lineups_body = _fetch_provider_json_guarded(
        "sofascore",
        SOFASCORE_LINEUPS_URL.format(event_id=matched_ev["id"]),
        breaker=breaker,
        http_status_fn=http_status_fn,
        extra_headers={"Origin": "https://www.sofascore.com", "Referer": "https://www.sofascore.com/"},
    )
    if not lineups_body:
        return {"confirmed": False, "source": None}
    parsed = parse_sofascore_lineup(lineups_body, event_meta=matched_ev)
    if parsed.get("confirmed"):
        breaker.record_hit("sofascore")
    elif parsed.get("rejected_reason"):
        breaker.record_rejection("sofascore", str(parsed["rejected_reason"]))
    return parsed


def fetch_fotmob_lineup_for_fixture(
    date_str: str,
    home_team: str,
    away_team: str,
    breaker: FallbackCircuitBreaker,
    matches_cache: dict[str, list[dict[str, Any]]],
    http_status_fn: Callable[..., tuple[dict[str, Any] | None, int | None, str | None]] = _http_get_json_status,
) -> dict[str, Any]:
    """Fetch official confirmed starting XI from FotMob keyless JSON with breaker & gender guard."""
    if breaker.is_open("fotmob"):
        return {"confirmed": False, "source": None, "rejected_reason": "circuit_open"}
    if detect_gender(home_team, away_team) == "female":
        breaker.record_rejection("fotmob", "gender_mismatch")
        return {"confirmed": False, "source": None, "rejected_reason": "gender_mismatch"}

    try:
        dt = datetime.strptime(date_str[:10], "%Y-%m-%d").date()
        date_keys = [dt.strftime("%Y%m%d"), (dt - timedelta(days=1)).strftime("%Y%m%d")]
    except ValueError:
        return {"confirmed": False, "source": None}

    matched_meta: dict[str, Any] | None = None
    for dkey in date_keys:
        if dkey not in matches_cache:
            if breaker.is_open("fotmob"):
                break
            body = _fetch_provider_json_guarded(
                "fotmob",
                FOTMOB_MATCHES_URL.format(date_ymd=dkey),
                breaker=breaker,
                http_status_fn=http_status_fn,
                extra_headers={"Origin": "https://www.fotmob.com", "Referer": "https://www.fotmob.com/"},
            )
            flat_matches: list[dict[str, Any]] = []
            for lg_grp in (body or {}).get("leagues") or []:
                if not isinstance(lg_grp, dict):
                    continue
                lg_name = str(lg_grp.get("name") or "")
                for m in lg_grp.get("matches") or []:
                    if isinstance(m, dict) and m.get("id"):
                        flat_matches.append(
                            {
                                "id": m.get("id"),
                                "league_name": lg_name,
                                "home_name": str((m.get("home") or {}).get("name") or ""),
                                "away_name": str((m.get("away") or {}).get("name") or ""),
                            }
                        )
            matches_cache[dkey] = flat_matches

        for m in matches_cache[dkey]:
            if detect_gender(m.get("league_name"), m.get("home_name"), m.get("away_name")) == "female":
                continue
            if _teams_match(home_team, m.get("home_name", ""), expected_gender="male") and _teams_match(
                away_team, m.get("away_name", ""), expected_gender="male"
            ):
                matched_meta = m
                break
        if matched_meta:
            break

    if not matched_meta or not matched_meta.get("id"):
        return {"confirmed": False, "source": None}

    details_body = _fetch_provider_json_guarded(
        "fotmob",
        FOTMOB_DETAILS_URL.format(match_id=matched_meta["id"]),
        breaker=breaker,
        http_status_fn=http_status_fn,
        extra_headers={"Origin": "https://www.fotmob.com", "Referer": "https://www.fotmob.com/"},
    )
    if not details_body:
        return {"confirmed": False, "source": None}
    parsed = parse_fotmob_lineup(details_body, match_meta=matched_meta)
    if parsed.get("confirmed"):
        breaker.record_hit("fotmob")
    elif parsed.get("rejected_reason"):
        breaker.record_rejection("fotmob", str(parsed["rejected_reason"]))
    return parsed


def fetch_lineup_with_fallback(
    league: str,
    date_str: str,
    home_team: str,
    away_team: str,
    scoreboard_cache: dict[tuple[str, str], list[dict[str, Any]]],
    fallback_enabled: bool = False,
    breaker: FallbackCircuitBreaker | None = None,
    fallback_caches: dict[str, dict[str, list[dict[str, Any]]]] | None = None,
    espn_http_fn: Callable[[str], dict[str, Any] | None] = _http_get_json,
    fallback_http_fn: Callable[..., tuple[dict[str, Any] | None, int | None, str | None]] = _http_get_json_status,
) -> dict[str, Any]:
    """Fetch official starting XI from ESPN first; optionally cascade to keyless JSON fallbacks."""
    if detect_gender(league, home_team, away_team) == "female":
        return {"confirmed": False, "source": None, "rejected_reason": "gender_mismatch"}

    espn_res = fetch_espn_lineup_for_fixture(
        league=league,
        date_str=date_str,
        home_team=home_team,
        away_team=away_team,
        scoreboard_cache=scoreboard_cache,
        http_get_fn=espn_http_fn,
    )
    if espn_res.get("confirmed"):
        espn_res.setdefault("source", "espn")
        return espn_res

    if not fallback_enabled:
        return espn_res

    br = breaker or FallbackCircuitBreaker()
    caches = fallback_caches if fallback_caches is not None else {"sofascore": {}, "fotmob": {}}

    sf_res = fetch_sofascore_lineup_for_fixture(
        date_str=date_str,
        home_team=home_team,
        away_team=away_team,
        breaker=br,
        events_cache=caches.setdefault("sofascore", {}),
        http_status_fn=fallback_http_fn,
    )
    if sf_res.get("confirmed"):
        return sf_res

    fm_res = fetch_fotmob_lineup_for_fixture(
        date_str=date_str,
        home_team=home_team,
        away_team=away_team,
        breaker=br,
        matches_cache=caches.setdefault("fotmob", {}),
        http_status_fn=fallback_http_fn,
    )
    if fm_res.get("confirmed"):
        return fm_res

    return {"confirmed": False, "source": None}


def probe_keyless_fallback_providers(
    date_iso: str | None = None,
    http_status_fn: Callable[..., tuple[dict[str, Any] | None, int | None, str | None]] = _http_get_json_status,
) -> dict[str, Any]:
    """Run a single lightweight availability probe against SofaScore & FotMob (timeout <= 5s, 0 retry)."""
    target_dt = datetime.strptime(date_iso[:10], "%Y-%m-%d") if date_iso else datetime.now(HKT)
    iso_s = target_dt.strftime("%Y-%m-%d")
    ymd_s = target_dt.strftime("%Y%m%d")

    probes = [
        (
            "sofascore",
            SOFASCORE_EVENTS_URL.format(date_iso=iso_s),
            {"Origin": "https://www.sofascore.com", "Referer": "https://www.sofascore.com/"},
        ),
        (
            "fotmob",
            FOTMOB_MATCHES_URL.format(date_ymd=ymd_s),
            {"Origin": "https://www.fotmob.com", "Referer": "https://www.fotmob.com/"},
        ),
    ]
    report: dict[str, Any] = {"date": iso_s, "providers": {}}
    for name, url, hdrs in probes:
        t0 = time.monotonic()
        body, status, err = http_status_fn(url, FALLBACK_HTTP_TIMEOUT_SEC, hdrs)
        ms = round((time.monotonic() - t0) * 1000.0, 1)
        count = 0
        if isinstance(body, dict):
            if name == "sofascore":
                count = len(body.get("events") or [])
            elif name == "fotmob":
                count = sum(len(lg.get("matches") or []) for lg in (body.get("leagues") or []) if isinstance(lg, dict))
        report["providers"][name] = {
            "ok": status == 200 and body is not None,
            "http_status": status,
            "error": err,
            "items": count,
            "elapsed_ms": ms,
        }
    return report


# ---------------------------------------------------------------------------
# 3. Pure-Python Dixon-Coles Score Matrix & 50/50 Blended EV Recalculation
# ---------------------------------------------------------------------------
def _poisson_pmf(k: int, lam: float) -> float:
    lam_c = max(0.05, lam)
    return math.exp(-lam_c) * (lam_c ** k) / math.factorial(k)


def _dc_tau(x: int, y: int, lam: float, mu: float, rho: float) -> float:
    if x == 0 and y == 0:
        return max(0.01, 1.0 - lam * mu * rho)
    if x == 0 and y == 1:
        return max(0.01, 1.0 + lam * rho)
    if x == 1 and y == 0:
        return max(0.01, 1.0 + mu * rho)
    if x == 1 and y == 1:
        return max(0.01, 1.0 - rho)
    return 1.0


def _score_matrix(lam: float, mu: float, rho: float = -0.05, max_goals: int = 8) -> list[list[float]]:
    mat = [[0.0] * (max_goals + 1) for _ in range(max_goals + 1)]
    total = 0.0
    for i in range(max_goals + 1):
        pi = _poisson_pmf(i, lam)
        for j in range(max_goals + 1):
            p = pi * _poisson_pmf(j, mu) * _dc_tau(i, j, lam, mu, rho)
            mat[i][j] = p
            total += p
    if total > 0:
        for i in range(max_goals + 1):
            for j in range(max_goals + 1):
                mat[i][j] /= total
    return mat


def _devig(odds_list: list[float | None]) -> list[float | None]:
    if any(o is None or o <= 1.0 for o in odds_list):
        return [None for _ in odds_list]
    invs = [1.0 / float(o) for o in odds_list if o is not None]
    s = sum(invs)
    return [v / s for v in invs] if s > 0 else [None for _ in odds_list]


def _settle_ah_ev(mat: list[list[float]], line: float, odds_val: float, side: str) -> tuple[float, float, float]:
    """Compute (win_prob, push_prob, expected_return) for Asian Handicap (incl. quarter lines)."""
    sub_lines = [line - 0.25, line + 0.25] if abs((line * 4) % 2) == 1 else [line]
    w_tot = p_tot = ret_tot = 0.0
    for sl in sub_lines:
        w = pu = lo = 0.0
        for i, row in enumerate(mat):
            for j, prob in enumerate(row):
                diff = (i - j) + sl if side == "H" else (j - i) - sl
                if diff > 1e-6:
                    w += prob
                elif abs(diff) <= 1e-6:
                    pu += prob
                else:
                    lo += prob
        w_tot += w / len(sub_lines)
        p_tot += pu / len(sub_lines)
        ret_tot += (w * (odds_val - 1.0) - lo) / len(sub_lines)
    return w_tot, p_tot, ret_tot


def recompute_analysis_post_lineup(
    analysis: dict[str, Any],
    odds: Mapping[str, Any],
    delta_xg_home: float,
    delta_xg_away: float,
    rho: float = -0.05,
    risk_settings: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Recompute probabilities, 50/50 market-blended EV%, risk guardrails & is_parlay_anchor."""
    cfg = {**DEFAULT_SETTINGS, **(risk_settings or {})}
    out = json.loads(json.dumps(analysis))  # Safe deep copy

    goals = out.setdefault("goals", {})
    base_xg_h = float(goals.get("xg_home", 1.35))
    base_xg_a = float(goals.get("xg_away", 1.10))
    new_xg_h = round(max(0.25, base_xg_h + delta_xg_home), 2)
    new_xg_a = round(max(0.25, base_xg_a + delta_xg_away), 2)
    goals["xg_home"] = new_xg_h
    goals["xg_away"] = new_xg_a

    mat = _score_matrix(new_xg_h, new_xg_a, rho=rho)
    p_h = p_d = p_a = p_o25 = p_btts = 0.0
    for i, row in enumerate(mat):
        for j, pr in enumerate(row):
            if i > j:
                p_h += pr
            elif i == j:
                p_d += pr
            else:
                p_a += pr
            if i + j > 2.5:
                p_o25 += pr
            if i >= 1 and j >= 1:
                p_btts += pr

    # If lineup delta was non-zero, blend updated Poisson shift cleanly onto ensemble probabilities
    old_probs = out.get("ensemble") or out.get("probabilities") or {"H": p_h, "D": p_d, "A": p_a}
    if abs(delta_xg_home) > 1e-6 or abs(delta_xg_away) > 1e-6:
        old_mat = _score_matrix(base_xg_h, base_xg_a, rho=rho)
        old_ph = sum(old_mat[i][j] for i in range(9) for j in range(9) if i > j)
        old_pd = sum(old_mat[i][j] for i in range(9) for j in range(9) if i == j)
        old_pa = sum(old_mat[i][j] for i in range(9) for j in range(9) if i < j)
        raw_h = max(0.02, float(old_probs.get("H", old_ph)) + (p_h - old_ph))
        raw_d = max(0.02, float(old_probs.get("D", old_pd)) + (p_d - old_pd))
        raw_a = max(0.02, float(old_probs.get("A", old_pa)) + (p_a - old_pa))
        s = raw_h + raw_d + raw_a
        ens_h, ens_d, ens_a = raw_h / s, raw_d / s, raw_a / s
    else:
        ens_h = float(old_probs.get("H", p_h))
        ens_d = float(old_probs.get("D", p_d))
        ens_a = float(old_probs.get("A", p_a))

    new_ens = {
        "H": round(ens_h, 4),
        "D": round(ens_d, 4),
        "A": round(ens_a, 4),
    }
    out["ensemble"] = new_ens
    top_sel, top_lbl, top_pr = max(
        (("H", "主勝", ens_h), ("D", "和局", ens_d), ("A", "客勝", ens_a)),
        key=lambda x: x[2],
    )
    out["top_pick"] = {"selection": top_sel, "label": top_lbl, "prob": round(top_pr, 4)}
    goals["over_25"] = round(p_o25, 4)
    goals["under_25"] = round(1.0 - p_o25, 4)
    goals["btts_yes"] = round(p_btts, 4)
    goals["btts_no"] = round(1.0 - p_btts, 4)

    # Cup / mismatch context
    elo = out.get("elo") or {}
    match_risk = assess_match_risk(
        league=str(out.get("league") or ""),
        elo_h=float(elo.get("home", 1500.0)),
        elo_a=float(elo.get("away", 1500.0)),
        xg_home=new_xg_h,
        xg_away=new_xg_a,
        settings=cfg,
    )
    out["match_risk"] = match_risk

    # Rebuild 1X2 / OU25 / AH value markets with exact 50/50 market blend + risk guardrails
    markets: list[dict[str, Any]] = []
    oh, od, oa = odds.get("H"), odds.get("D"), odds.get("A")
    mkt_1x2 = _devig([oh, od, oa])
    for sel, lbl, mp, mkp, bo in (
        ("H", "主勝", ens_h, mkt_1x2[0], oh),
        ("D", "和局", ens_d, mkt_1x2[1], od),
        ("A", "客勝", ens_a, mkt_1x2[2], oa),
    ):
        blended = (0.5 * mp + 0.5 * mkp) if mkp is not None else mp
        ev = (blended * float(bo) - 1.0) if (bo and float(bo) > 1.0) else None
        raw_mkt = {
            "market": "1X2",
            "selection": sel,
            "label": lbl,
            "model_prob": round(blended, 4),
            "raw_model_prob": round(mp, 4),
            "implied_prob": round(mkp, 4) if mkp is not None else None,
            "fair_odds": round(1.0 / max(blended, 1e-4), 2),
            "book_odds": float(bo) if bo else None,
            "ev": round(ev, 4) if ev is not None else None,
        }
        markets.append(enrich_market_risk(raw_mkt, match_risk=match_risk, settings=cfg))

    oo, ou = odds.get("O25"), odds.get("U25")
    mkt_ou = _devig([oo, ou])
    ou_line = float(odds.get("OU_LINE") or 2.5)
    p_over_line = sum(mat[i][j] for i in range(9) for j in range(9) if (i + j) > ou_line)
    p_under_line = sum(mat[i][j] for i in range(9) for j in range(9) if (i + j) < ou_line)
    ou_denom = p_over_line + p_under_line
    p_o_eff = (p_over_line / ou_denom) if ou_denom > 0 else p_o25
    p_u_eff = 1.0 - p_o_eff

    for sel, lbl, mp, mkp, bo in (
        ("O25", f"大 {ou_line:g} 球", p_o_eff, mkt_ou[0], oo),
        ("U25", f"細 {ou_line:g} 球", p_u_eff, mkt_ou[1], ou),
    ):
        blended = (0.5 * mp + 0.5 * mkp) if mkp is not None else mp
        ev = (blended * float(bo) - 1.0) if (bo and float(bo) > 1.0) else None
        raw_mkt = {
            "market": "OU25",
            "selection": sel,
            "label": lbl,
            "model_prob": round(blended, 4),
            "raw_model_prob": round(mp, 4),
            "implied_prob": round(mkp, 4) if mkp is not None else None,
            "fair_odds": round(1.0 / max(blended, 1e-4), 2),
            "book_odds": float(bo) if bo else None,
            "ev": round(ev, 4) if ev is not None else None,
        }
        markets.append(enrich_market_risk(raw_mkt, match_risk=match_risk, settings=cfg))

    ah_line = odds.get("AH_LINE")
    ahh, aha = odds.get("AHH"), odds.get("AHA")
    if ah_line is not None and ahh and aha and float(ahh) > 1.0 and float(aha) > 1.0:
        mkt_ah = _devig([ahh, aha])
        for sel, lbl, side, mkp, bo in (
            ("AH_H", f"主讓 {float(ah_line):+g}", "H", mkt_ah[0], float(ahh)),
            ("AH_A", f"客受讓 {-float(ah_line):+g}", "A", mkt_ah[1], float(aha)),
        ):
            w_p, push_p, _ = _settle_ah_ev(mat, float(ah_line), bo, side)
            no_push = max(1e-4, 1.0 - push_p)
            mp_eff = w_p / no_push
            blended = (0.5 * mp_eff + 0.5 * mkp) if mkp is not None else mp_eff
            ev = (blended * bo - 1.0) * no_push
            raw_mkt = {
                "market": "AH",
                "selection": sel,
                "label": lbl,
                "model_prob": round(blended, 4),
                "raw_model_prob": round(mp_eff, 4),
                "implied_prob": round(mkp, 4) if mkp is not None else None,
                "fair_odds": round(1.0 / max(blended, 1e-4), 2),
                "book_odds": bo,
                "ev": round(ev, 4),
                "non_loss_prob": round(min(1.0, blended * no_push + push_p), 4),
            }
            markets.append(enrich_market_risk(raw_mkt, match_risk=match_risk, settings=cfg))

    out["markets"] = markets
    best_bet, flagged_longshot = select_best_value_bet(markets)
    out["best_value_bet"] = best_bet
    out["flagged_longshot_bet"] = flagged_longshot

    # Contrarian check (expected total goals > 2.4 betting Under)
    exp_total = new_xg_h + new_xg_a
    is_volatile = False
    vol_reason = ""
    if best_bet and best_bet.get("selection") == "U25" and exp_total > 2.4:
        is_volatile = True
        vol_reason = f"預期總入球 {exp_total:.2f} > 2.4 逆買細波"
    elif best_bet and best_bet.get("book_odds") and float(best_bet["book_odds"]) >= 5.0:
        is_volatile = True
        vol_reason = f"逆市場高賠冷門 (@{float(best_bet['book_odds']):.2f})"
    contrarian_info = {"is_volatile": is_volatile, "reason": vol_reason}

    anchor = evaluate_parlay_anchor(
        best_bet=best_bet,
        contrarian_info=contrarian_info,
        settings=cfg,
    )
    is_anc = bool(anchor["is_parlay_anchor"])
    contrarian_info["is_parlay_anchor"] = is_anc
    out["contrarian"] = contrarian_info
    out["is_parlay_anchor"] = is_anc
    out["parlay_anchor_reasons"] = anchor.get("reject_reasons", [])
    if isinstance(best_bet, dict):
        best_bet["is_parlay_anchor"] = is_anc
    return out


# ---------------------------------------------------------------------------
# 4. Snapshot Orchestration & Semantic Hash Change Detection
# ---------------------------------------------------------------------------
def compute_snapshot_semantic_hash(snapshot: Mapping[str, Any]) -> str:
    """Hash only meaningful fixture predictions/odds/lineups (ignoring volatile timestamps)."""
    digest_payload: list[dict[str, Any]] = []
    for item in snapshot.get("fixtures") or []:
        an = item.get("analysis") or {}
        lm = item.get("lineup_meta") or {}
        bv = an.get("best_value_bet") or {}
        digest_payload.append(
            {
                "k": make_fixture_key(item),
                "odds": item.get("odds") or {},
                "probs": an.get("ensemble") or an.get("probabilities") or {},
                "xg": [
                    (an.get("goals") or {}).get("xg_home"),
                    (an.get("goals") or {}).get("xg_away"),
                ],
                "bv": [bv.get("market"), bv.get("selection"), bv.get("ev"), bv.get("book_odds")],
                "anc": bool(an.get("is_parlay_anchor", False)),
                "l_status": lm.get("status"),
                "l_form": [lm.get("home_formation"), lm.get("away_formation")],
                "l_st": [lm.get("home_starters") or [], lm.get("away_starters") or []],
            }
        )
    digest_payload.sort(key=lambda r: r["k"])
    raw = json.dumps(digest_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _fetch_latest_hkjc_flat_odds_map(
    client: HKJCFootballClient | None = None,
    known_teams_by_league: Mapping[str, set[str]] | None = None,
) -> dict[tuple[str, str], dict[str, Any]]:
    """Fetch latest HKJC Football pre-match odds (incl. FHA/FHL) with strict gender & in-play guards."""
    try:
        cli = client or HKJCFootballClient(page_size=25, max_pages=3, request_delay_sec=0.35)
        res = cli.fetch_matches()
    except Exception:
        return {}
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for pm in res.get("matches") or []:
        if not isinstance(pm, Mapping):
            continue
        # Strict gender hard-isolation & in-play exclusion
        if pm.get("is_inplay") or pm.get("gender") == "female":
            continue
        lg = pm.get("league")
        if not lg or lg not in LEAGUES:
            continue
        known = (known_teams_by_league or {}).get(str(lg))
        home_canon = resolve_hkjc_team_name(pm.get("home_team_obj"), known_teams=known, expected_gender="male")
        away_canon = resolve_hkjc_team_name(pm.get("away_team_obj"), known_teams=known, expected_gender="male")
        if not home_canon or not away_canon:
            continue
        if detect_gender(home_canon, away_canon) == "female":
            continue
        flat = extract_hkjc_fixture_odds(pm)
        if not flat:
            continue
        hk = _fold_name(home_canon)
        ak = _fold_name(away_canon)
        if hk and ak:
            out[(hk, ak)] = {
                "H": flat.get("odds_h"),
                "D": flat.get("odds_d"),
                "A": flat.get("odds_a"),
                "OU_LINE": flat.get("ou_line"),
                "O25": flat.get("odds_o25"),
                "U25": flat.get("odds_u25"),
                "AH_LINE": flat.get("ah_line"),
                "AHH": flat.get("odds_ahh"),
                "AHA": flat.get("odds_aha"),
                "CORNER_LINE": flat.get("corner_line"),
                "CO": flat.get("odds_co"),
                "CU": flat.get("odds_cu"),
                "HT_H": flat.get("odds_ht_h"),
                "HT_D": flat.get("odds_ht_d"),
                "HT_A": flat.get("odds_ht_a"),
                "HT_OU_LINE": flat.get("ht_ou_line"),
                "HT_O": flat.get("odds_ht_o"),
                "HT_U": flat.get("odds_ht_u"),
            }
    return out


def _enforce_confirmed_lineup_guards(
    lineup_data: Mapping[str, Any] | None,
    home_team: str,
    away_team: str,
    league: str,
) -> dict[str, Any]:
    """Final validation gate on any provider payload: reject female, predicted, or <11 starters."""
    if not isinstance(lineup_data, Mapping):
        return {"confirmed": False, "source": None}
    if detect_gender(league, home_team, away_team) == "female":
        return {"confirmed": False, "source": None, "rejected_reason": "gender_mismatch"}
    if lineup_data.get("confirmed") is not True:
        return {"confirmed": False, "source": None, "rejected_reason": lineup_data.get("rejected_reason")}
    h_st = list(lineup_data.get("home_starters") or [])
    a_st = list(lineup_data.get("away_starters") or [])
    if len(h_st) < 11 or len(a_st) < 11:
        return {"confirmed": False, "source": None, "rejected_reason": "incomplete_xi"}
    out = dict(lineup_data)
    out["home_starters"] = h_st[:11]
    out["away_starters"] = a_st[:11]
    out["source"] = lineup_data.get("source") or "espn"
    return out


def update_snapshot_with_lineups(
    snapshot: dict[str, Any],
    now_hkt: datetime | None = None,
    minutes_before: int = 90,
    minutes_after: int = 15,
    lineup_fetcher: Callable[..., dict[str, Any]] | None = None,
    hkjc_odds_map: Mapping[tuple[str, str], dict[str, Any]] | None = None,
    fetch_hkjc: bool = True,
    fallback_enabled: bool | None = None,
    espn_http_fn: Callable[[str], dict[str, Any] | None] = _http_get_json,
    fallback_http_fn: Callable[..., tuple[dict[str, Any] | None, int | None, str | None]] = _http_get_json_status,
    hkjc_client: HKJCFootballClient | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Update fixtures in kickoff window with confirmed lineups + latest HKJC odds.

    Returns (updated_snapshot, summary_dict_with_changed_flag).
    """
    t_start = time.monotonic()
    now = now_hkt or datetime.now(HKT)
    ts_str = now.strftime("%Y-%m-%d %H:%M HKT")
    before_hash = compute_snapshot_semantic_hash(snapshot)
    use_fallback = is_lineup_fallback_enabled(fallback_enabled)
    breaker = FallbackCircuitBreaker()
    fallback_caches: dict[str, dict[str, list[dict[str, Any]]]] = {"sofascore": {}, "fotmob": {}}
    source_hits: dict[str, int] = {}

    fixtures = snapshot.get("fixtures") or []
    # Step 1: Ensure every fixture has a preserved pre_lineup baseline
    for item in fixtures:
        ensure_pre_lineup_baseline(item, str(snapshot.get("generated_at_hkt") or ts_str))

    window_items = [
        item
        for item in fixtures
        if is_within_lineup_window(
            str(item.get("date") or ""),
            str(item.get("time") or ""),
            now_hkt=now,
            minutes_before=minutes_before,
            minutes_after=minutes_after,
        )
    ]

    if not window_items:
        return snapshot, {
            "changed": False,
            "window_matches": 0,
            "confirmed_count": 0,
            "unconfirmed_count": 0,
            "source_hits": {},
            "fallback_enabled": use_fallback,
            "fallback_stats": {},
            "elapsed_sec": round(time.monotonic() - t_start, 3),
            "updated_at_hkt": ts_str,
        }

    # Build known teams per league from snapshot for accurate HKJC team canonicalization
    known_by_lg: dict[str, set[str]] = {}
    for item in fixtures:
        lg_k = str(item.get("league") or "")
        an_k = item.get("analysis") or {}
        if lg_k:
            s = known_by_lg.setdefault(lg_k, set())
            if an_k.get("home_team"):
                s.add(str(an_k["home_team"]))
            if an_k.get("away_team"):
                s.add(str(an_k["away_team"]))

    # Step 2: Fetch latest HKJC odds once for all in-window matches
    odds_lookup = (
        dict(hkjc_odds_map)
        if hkjc_odds_map is not None
        else (_fetch_latest_hkjc_flat_odds_map(client=hkjc_client, known_teams_by_league=known_by_lg) if fetch_hkjc else {})
    )
    sb_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
    confirmed_cnt = 0
    unconfirmed_cnt = 0

    for item in window_items:
        an = item.get("analysis") or {}
        home = str(an.get("home_team") or "")
        away = str(an.get("away_team") or "")
        lg = str(item.get("league") or "")
        if item.get("gender") == "female" or detect_gender(lg, item.get("league_zh"), home, away) == "female":
            continue
        lm = ensure_pre_lineup_baseline(item, str(snapshot.get("generated_at_hkt") or ts_str))

        # Match latest HKJC odds if available
        f_home, f_away = _fold_name(home), _fold_name(away)
        live_odds = odds_lookup.get((f_home, f_away))
        if live_odds is None:
            for (ok_h, ok_a), ov in odds_lookup.items():
                if _teams_match(home, ok_h, expected_gender="male") and _teams_match(away, ok_a, expected_gender="male"):
                    live_odds = ov
                    break

        merged_odds = dict(item.get("odds") or {})
        if live_odds:
            for k, v in live_odds.items():
                if v is not None:
                    merged_odds[k] = v
            item["odds"] = merged_odds
            src = str(item.get("source") or "")
            if "HKJC" not in src:
                item["source"] = f"{src}+HKJC正選賠率" if src else "HKJC正選賠率"

        # Fetch official starting XI
        if lineup_fetcher is not None:
            raw_lineup = lineup_fetcher(lg, str(item.get("date") or ""), home, away)
        else:
            raw_lineup = fetch_lineup_with_fallback(
                league=lg,
                date_str=str(item.get("date") or ""),
                home_team=home,
                away_team=away,
                scoreboard_cache=sb_cache,
                fallback_enabled=use_fallback,
                breaker=breaker,
                fallback_caches=fallback_caches,
                espn_http_fn=espn_http_fn,
                fallback_http_fn=fallback_http_fn,
            )

        lineup_data = _enforce_confirmed_lineup_guards(raw_lineup, home_team=home, away_team=away, league=lg)
        adj = evaluate_lineup_xg_adjustment(lineup_data)
        lm["status"] = adj["status"]
        lm["updated_at_hkt"] = ts_str
        lm["summary_zh"] = adj["summary_zh"]

        if adj["status"] == "LINEUP_CONFIRMED":
            confirmed_cnt += 1
            src_name = str(lineup_data.get("source") or "espn")
            lm["source"] = src_name
            source_hits[src_name] = source_hits.get(src_name, 0) + 1
            lm["home_formation"] = lineup_data.get("home_formation")
            lm["away_formation"] = lineup_data.get("away_formation")
            lm["home_starters"] = list(lineup_data.get("home_starters") or [])
            lm["away_starters"] = list(lineup_data.get("away_starters") or [])
            lm["home_missing_count"] = int(lineup_data.get("home_missing_count") or 0)
            lm["away_missing_count"] = int(lineup_data.get("away_missing_count") or 0)

            # Recompute strictly from pre_lineup baseline xG/probs so repeated runs are idempotent!
            pre = lm["pre_lineup"]
            base_an = json.loads(json.dumps(an))
            base_an["ensemble"] = dict(pre["probs"])
            base_an.setdefault("goals", {})["xg_home"] = pre["xg_home"]
            base_an["goals"]["xg_away"] = pre["xg_away"]

            rho = float(((snapshot.get("sim_models") or {}).get(lg) or {}).get("rho", -0.05))
            new_an = recompute_analysis_post_lineup(
                analysis=base_an,
                odds=merged_odds,
                delta_xg_home=float(adj["delta_xg_home"]),
                delta_xg_away=float(adj["delta_xg_away"]),
                rho=rho,
                risk_settings=snapshot.get("risk_settings"),
            )
            item["analysis"] = new_an
            post_rec = build_stage_record(item, ts_str)
            lm["post_lineup"] = post_rec
            lm["diff"] = compute_lineup_diff(pre, post_rec)
        else:
            unconfirmed_cnt += 1
            lm["source"] = None
            # Keep initial pre_lineup probabilities untouched; mark LINEUP_UNCONFIRMED explicitly
            lm["post_lineup"] = None
            lm["diff"] = None

    after_hash = compute_snapshot_semantic_hash(snapshot)
    changed = after_hash != before_hash

    if changed:
        # Re-sort fixtures so newly upgraded anchors / higher EV rise to top
        fixtures.sort(
            key=lambda x: (
                1 if (x.get("analysis") or {}).get("is_parlay_anchor") else 0,
                1 if (x.get("analysis") or {}).get("best_value_bet") is not None else 0,
                ((x.get("analysis") or {}).get("best_value_bet") or {}).get("ev", -1.0),
                ((x.get("analysis") or {}).get("rules") or {}).get("signal_score", 0),
            ),
            reverse=True,
        )
        snapshot["generated_at_hkt"] = ts_str
        snapshot["lineup_updated_at_hkt"] = ts_str
        snapshot["lineup_confirmed_count"] = sum(
            1 for f in fixtures if (f.get("lineup_meta") or {}).get("status") == "LINEUP_CONFIRMED"
        )
        if isinstance(snapshot.get("status"), dict):
            snapshot["status"]["updated_at"] = ts_str

    return snapshot, {
        "changed": changed,
        "window_matches": len(window_items),
        "confirmed_count": confirmed_cnt,
        "unconfirmed_count": unconfirmed_cnt,
        "source_hits": source_hits,
        "fallback_enabled": use_fallback,
        "fallback_stats": breaker.stats,
        "elapsed_sec": round(time.monotonic() - t_start, 3),
        "updated_at_hkt": ts_str,
        "before_hash": before_hash[:12],
        "after_hash": after_hash[:12],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Update FootballAnalyzer snapshot.json with pre-kickoff starting XIs & latest HKJC odds")
    parser.add_argument("--snapshot", default=str(BASE_DIR / "dist" / "data" / "snapshot.json"), help="Local input snapshot.json path")
    parser.add_argument("--live-url", default="", help="Optional live GitHub Pages snapshot.json URL to bootstrap from if local snapshot is absent or older")
    parser.add_argument("--output", default=str(BASE_DIR / "dist" / "data" / "snapshot.json"), help="Output snapshot.json path")
    parser.add_argument("--window-minutes", type=int, default=90, help="Pre-kickoff window in minutes (default 90)")
    parser.add_argument("--enable-fallback", action="store_true", help="Enable keyless public JSON fallback providers (overrides LINEUP_FALLBACK_ENABLED)")
    parser.add_argument("--probe-fallback", action="store_true", help="Run a single availability probe against keyless JSON fallback providers and log status")
    args = parser.parse_args()

    if args.probe_fallback:
        probe_res = probe_keyless_fallback_providers()
        print("🔍 無 Key 公開 JSON 來源實測結果：" + json.dumps(probe_res, ensure_ascii=False))

    snap_path = Path(args.snapshot)
    snapshot: dict[str, Any] | None = None

    if args.live_url:
        live_url = f"{args.live_url}?t={int(datetime.now().timestamp())}"
        snapshot = _http_get_json(live_url, timeout=20)
        if snapshot:
            print(f"已從雲端載入現有快照基準：{args.live_url}（{len(snapshot.get('fixtures', []))} 場）")

    if snapshot is None and snap_path.exists():
        snapshot = json.loads(snap_path.read_text(encoding="utf-8"))
        print(f"已從本機載入現有快照基準：{snap_path}（{len(snapshot.get('fixtures', []))} 場）")

    if not snapshot:
        print("找不到現有 snapshot.json，略過正選增量更新。")
        gh_out = os.environ.get("GITHUB_OUTPUT")
        if gh_out:
            with open(gh_out, "a", encoding="utf-8") as fh:
                fh.write("changed=false\n")
        return 0

    fb_override = True if args.enable_fallback else None
    updated, summary = update_snapshot_with_lineups(
        snapshot=snapshot,
        minutes_before=args.window_minutes,
        fallback_enabled=fb_override,
    )
    print(
        f"正選更新檢查完成：開波窗內 {summary['window_matches']} 場｜"
        f"已確認正選 {summary['confirmed_count']} 場｜未確認 {summary['unconfirmed_count']} 場｜"
        f"來源命中={summary['source_hits']}｜fallback_enabled={summary['fallback_enabled']}｜"
        f"耗時={summary['elapsed_sec']}s｜資料有變更={summary['changed']}"
    )
    if summary.get("fallback_stats"):
        print("Fallback 統計：" + json.dumps(summary["fallback_stats"], ensure_ascii=False))

    out_path = Path(args.output)
    if summary["changed"] or not out_path.exists():
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(updated, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        print(f"已寫入更新後快照：{out_path}")

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"changed={'true' if summary['changed'] else 'false'}\n")
            fh.write(f"confirmed_count={summary['confirmed_count']}\n")
            fh.write(f"window_matches={summary['window_matches']}\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
