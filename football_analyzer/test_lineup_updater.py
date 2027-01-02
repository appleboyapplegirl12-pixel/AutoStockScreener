"""Unit tests for pre-kickoff lineup updater, pre/post diff, LINEUP_UNCONFIRMED fallback, and idempotency."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from hkjc_odds_fetcher import HKJCFootballClient
from lineup_updater import (
    FALLBACK_HTTP_TIMEOUT_SEC,
    FallbackCircuitBreaker,
    HKT,
    _fetch_latest_hkjc_flat_odds_map,
    _teams_match,
    compute_snapshot_semantic_hash,
    fetch_lineup_with_fallback,
    is_lineup_fallback_enabled,
    is_within_lineup_window,
    parse_espn_summary_lineup,
    parse_fotmob_lineup,
    parse_sofascore_lineup,
    update_snapshot_with_lineups,
)


def _sample_snapshot() -> dict:
    return {
        "mode": "static",
        "generated_at_hkt": "2026-12-19 12:00 HKT",
        "status": {"ok": True, "updated_at": "2026-12-19 12:00 HKT", "fixtures_count": 2},
        "sim_models": {"E0": {"rho": -0.05}},
        "fixtures": [
            {
                "league": "E0",
                "league_zh": "英超",
                "date": "2026-12-19",
                "time": "23:00",
                "source": "football-data.co.uk",
                "odds": {"H": 2.00, "D": 3.50, "A": 3.80, "O25": 1.90, "U25": 1.90},
                "analysis": {
                    "league": "E0",
                    "home_team": "Arsenal",
                    "away_team": "Chelsea",
                    "elo": {"home": 1720.0, "away": 1610.0},
                    "ensemble": {"H": 0.58, "D": 0.23, "A": 0.19},
                    "goals": {"xg_home": 1.72, "xg_away": 1.02, "over_25": 0.53, "under_25": 0.47, "btts_yes": 0.52, "btts_no": 0.48},
                    "best_value_bet": {
                        "market": "1X2",
                        "selection": "H",
                        "label": "主勝",
                        "book_odds": 2.00,
                        "model_prob": 0.522,
                        "ev": 0.044,
                        "kelly_pct": 1.1,
                    },
                    "is_parlay_anchor": False,
                    "contrarian": {"is_volatile": False, "is_parlay_anchor": False},
                    "rules": {"signal_score": 76, "tags": []},
                },
            },
            {
                "league": "E0",
                "league_zh": "英超",
                "date": "2026-12-20",
                "time": "04:00",
                "source": "football-data.co.uk",
                "odds": {"H": 1.85, "D": 3.60, "A": 4.20},
                "analysis": {
                    "league": "E0",
                    "home_team": "Liverpool",
                    "away_team": "Everton",
                    "elo": {"home": 1750.0, "away": 1520.0},
                    "ensemble": {"H": 0.60, "D": 0.23, "A": 0.17},
                    "goals": {"xg_home": 1.90, "xg_away": 0.85, "over_25": 0.55, "under_25": 0.45, "btts_yes": 0.46, "btts_no": 0.54},
                    "best_value_bet": None,
                    "is_parlay_anchor": False,
                    "contrarian": {"is_volatile": False, "is_parlay_anchor": False},
                    "rules": {"signal_score": 80, "tags": []},
                },
            },
        ],
    }


class TestLineupUpdater(unittest.TestCase):
    def test_kickoff_window_check(self) -> None:
        now = datetime(2026, 12, 19, 22, 0, tzinfo=HKT)
        self.assertTrue(is_within_lineup_window("2026-12-19", "23:00", now, minutes_before=90))
        self.assertTrue(is_within_lineup_window("2026-12-19", "21:50", now, minutes_before=90, minutes_after=15))
        self.assertFalse(is_within_lineup_window("2026-12-20", "04:00", now, minutes_before=90))
        self.assertFalse(is_within_lineup_window("2026-12-19", "20:00", now, minutes_before=90, minutes_after=15))

    def test_parse_espn_summary_lineup(self) -> None:
        fake_summary = {
            "header": {
                "competitions": [
                    {
                        "competitors": [
                            {"homeAway": "home", "team": {"id": "1"}},
                            {"homeAway": "away", "team": {"id": "2"}},
                        ]
                    }
                ]
            },
            "rosters": [
                {
                    "homeAway": "home",
                    "formation": "4-3-3",
                    "roster": [{"starter": True, "athlete": {"shortName": f"H{i}"}} for i in range(1, 12)],
                },
                {
                    "homeAway": "away",
                    "formation": "5-4-1",
                    "roster": [{"starter": True, "athlete": {"shortName": f"A{i}"}} for i in range(1, 12)],
                },
            ],
            "injuries": [
                {"team": {"id": "1"}, "injuries": [{"status": "Out"}]},
                {"team": {"id": "2"}, "injuries": [{"status": "Out"}, {"status": "Suspended"}, {"status": "Doubtful"}]},
            ],
        }
        parsed = parse_espn_summary_lineup(fake_summary)
        self.assertTrue(parsed["confirmed"])
        self.assertEqual(parsed["home_formation"], "4-3-3")
        self.assertEqual(parsed["away_formation"], "5-4-1")
        self.assertEqual(len(parsed["home_starters"]), 11)
        self.assertEqual(parsed["home_missing_count"], 1)
        self.assertEqual(parsed["away_missing_count"], 3)

    def test_unconfirmed_lineup_keeps_pre_lineup_baseline(self) -> None:
        snap = _sample_snapshot()
        now = datetime(2026, 12, 19, 22, 0, tzinfo=HKT)
        updated, summary = update_snapshot_with_lineups(
            snap,
            now_hkt=now,
            minutes_before=90,
            lineup_fetcher=lambda lg, dt, h, a: {"confirmed": False},
            hkjc_odds_map={},
            fetch_hkjc=False,
        )
        self.assertEqual(summary["window_matches"], 1)
        self.assertEqual(summary["unconfirmed_count"], 1)
        self.assertEqual(summary["confirmed_count"], 0)
        arsenal = next(f for f in updated["fixtures"] if f["analysis"]["home_team"] == "Arsenal")
        self.assertEqual(arsenal["lineup_meta"]["status"], "LINEUP_UNCONFIRMED")
        self.assertIsNone(arsenal["lineup_meta"]["post_lineup"])
        self.assertEqual(arsenal["analysis"]["ensemble"]["H"], 0.58)

    def test_confirmed_lineup_updates_post_ev_anchor_and_is_idempotent(self) -> None:
        snap = _sample_snapshot()
        now = datetime(2026, 12, 19, 22, 0, tzinfo=HKT)

        confirmed_lineup = {
            "confirmed": True,
            "home_formation": "4-3-3",
            "away_formation": "4-2-3-1",
            "home_starters": [f"ArsenalP{i}" for i in range(1, 12)],
            "away_starters": [f"ChelseaP{i}" for i in range(1, 12)],
            "home_missing_count": 0,
            "away_missing_count": 4,  # Heavy away absences boost Home xG & win prob
        }
        # Latest HKJC odds realistic for strong favorite: post-lineup 50/50 blended prob >= 55% and EV >= +6%
        hkjc_map = {
            ("arsenal", "chelsea"): {
                "H": 1.96,
                "D": 3.70,
                "A": 4.10,
                "O25": 1.85,
                "U25": 1.95,
            }
        }

        updated, summary1 = update_snapshot_with_lineups(
            snap,
            now_hkt=now,
            minutes_before=90,
            lineup_fetcher=lambda lg, dt, h, a: confirmed_lineup,
            hkjc_odds_map=hkjc_map,
            fetch_hkjc=False,
        )
        self.assertTrue(summary1["changed"])
        self.assertEqual(summary1["confirmed_count"], 1)

        arsenal = next(f for f in updated["fixtures"] if f["analysis"]["home_team"] == "Arsenal")
        lm = arsenal["lineup_meta"]
        self.assertEqual(lm["status"], "LINEUP_CONFIRMED")
        # pre_lineup preserved at original 0.58
        self.assertEqual(lm["pre_lineup"]["probs"]["H"], 0.58)
        # post_lineup increased Home probability & EV
        self.assertGreater(lm["post_lineup"]["probs"]["H"], lm["pre_lineup"]["probs"]["H"])
        self.assertGreater(lm["diff"]["prob_h_delta"], 0.0)
        self.assertTrue(arsenal["analysis"]["is_parlay_anchor"])
        self.assertTrue(lm["diff"]["anchor_changed"])

        # Re-run 15 min later with IDENTICAL lineup & odds -> must report changed == False (no-op commit avoided!)
        h1 = compute_snapshot_semantic_hash(updated)
        updated2, summary2 = update_snapshot_with_lineups(
            updated,
            now_hkt=datetime(2026, 12, 19, 22, 15, tzinfo=HKT),
            minutes_before=90,
            lineup_fetcher=lambda lg, dt, h, a: confirmed_lineup,
            hkjc_odds_map=hkjc_map,
            fetch_hkjc=False,
        )
        self.assertFalse(summary2["changed"])
        self.assertEqual(h1, compute_snapshot_semantic_hash(updated2))
        self.assertEqual(arsenal["lineup_meta"]["source"], "espn")

    def test_teams_match_gender_hard_isolation_and_rivals(self) -> None:
        self.assertTrue(_teams_match("Sydney FC", "Sydney FC"))
        self.assertTrue(_teams_match("Arsenal", "Arsenal FC"))
        self.assertTrue(_teams_match("Man United", "Manchester United"))
        # Strict gender & youth hard-isolation
        self.assertFalse(_teams_match("Sydney FC", "Sydney FC (W)"))
        self.assertFalse(_teams_match("Sydney FC", "FC悉尼女足"))
        self.assertFalse(_teams_match("Brisbane Roar FC", "Brisbane Roar Women"))
        self.assertFalse(_teams_match("Arsenal", "Arsenal Ladies"))
        self.assertFalse(_teams_match("Arsenal", "Arsenal U21"))
        # City-rival collision guard
        self.assertFalse(_teams_match("Sydney FC", "Western Sydney Wanderers FC"))

    def test_hkjc_flat_odds_map_uses_client_with_gender_inplay_and_halftime(self) -> None:
        def _mock_transport(payload: dict) -> dict:
            ots = (payload.get("variables") or {}).get("fbOddsTypes") or []
            matches = [
                # 1. Valid men's pre-match AUS fixture (HAD + FHA + FHL)
                {
                    "id": "M_MEN",
                    "status": "Defined",
                    "kickOffTime": "2027-01-02T16:40:00+08:00",
                    "tournament": {"code": "AL", "name_ch": "澳洲職業聯賽", "name_en": "A-League"},
                    "homeTeam": {"name_ch": "FC悉尼", "name_en": "Sydney FC"},
                    "awayTeam": {"name_ch": "布里斯班獅吼", "name_en": "Brisbane Roar"},
                    "foPools": [
                        {
                            "oddsType": "HAD",
                            "status": "SELL",
                            "inplay": False,
                            "lines": [
                                {
                                    "lineId": "1",
                                    "status": "SELL",
                                    "condition": "",
                                    "main": True,
                                    "combinations": [
                                        {"str": "H", "status": "SELL", "currentOdds": "1.54"},
                                        {"str": "D", "status": "SELL", "currentOdds": "3.75"},
                                        {"str": "A", "status": "SELL", "currentOdds": "4.60"},
                                    ],
                                }
                            ],
                        },
                        {
                            "oddsType": "FHA",
                            "status": "SELL",
                            "inplay": False,
                            "lines": [
                                {
                                    "lineId": "2",
                                    "status": "SELL",
                                    "condition": "",
                                    "main": True,
                                    "combinations": [
                                        {"str": "H", "status": "SELL", "currentOdds": "2.00"},
                                        {"str": "D", "status": "SELL", "currentOdds": "2.28"},
                                        {"str": "A", "status": "SELL", "currentOdds": "4.85"},
                                    ],
                                }
                            ],
                        },
                        {
                            "oddsType": "FHL",
                            "status": "SELL",
                            "inplay": False,
                            "lines": [
                                {
                                    "lineId": "3",
                                    "status": "SELL",
                                    "condition": "1.5",
                                    "main": True,
                                    "combinations": [
                                        {"str": "H", "status": "SELL", "currentOdds": "2.35"},
                                        {"str": "L", "status": "SELL", "currentOdds": "1.52"},
                                    ],
                                }
                            ],
                        },
                    ],
                },
                # 2. Women's match MUST be excluded
                {
                    "id": "M_WOMEN",
                    "status": "Defined",
                    "kickOffTime": "2027-01-02T11:15:00+08:00",
                    "tournament": {"code": "ALW", "name_ch": "女子澳洲職業聯賽", "name_en": "A-League Women"},
                    "homeTeam": {"name_ch": "FC悉尼女足", "name_en": "Sydney FC (W)"},
                    "awayTeam": {"name_ch": "布里斯班獅吼女足", "name_en": "Brisbane Roar (W)"},
                    "foPools": [
                        {
                            "oddsType": "HAD",
                            "status": "SELL",
                            "inplay": False,
                            "lines": [
                                {
                                    "lineId": "1",
                                    "status": "SELL",
                                    "main": True,
                                    "combinations": [
                                        {"str": "H", "status": "SELL", "currentOdds": "2.01"},
                                        {"str": "D", "status": "SELL", "currentOdds": "2.76"},
                                        {"str": "A", "status": "SELL", "currentOdds": "3.50"},
                                    ],
                                }
                            ],
                        }
                    ],
                },
                # 3. In-play men's match MUST be excluded
                {
                    "id": "M_LIVE",
                    "status": "InPlay",
                    "kickOffTime": "2027-01-02T12:00:00+08:00",
                    "tournament": {"code": "EPL", "name_ch": "英超"},
                    "homeTeam": {"name_ch": "阿仙奴", "name_en": "Arsenal"},
                    "awayTeam": {"name_ch": "車路士", "name_en": "Chelsea"},
                    "runningResult": {"homeScore": 0, "awayScore": 0},
                    "foPools": [
                        {
                            "oddsType": "HAD",
                            "status": "SELL",
                            "inplay": True,
                            "lines": [
                                {
                                    "lineId": "1",
                                    "status": "SELL",
                                    "main": True,
                                    "combinations": [
                                        {"str": "H", "status": "SELL", "currentOdds": "1.99"},
                                        {"str": "D", "status": "SELL", "currentOdds": "2.10"},
                                        {"str": "A", "status": "SELL", "currentOdds": "5.50"},
                                    ],
                                }
                            ],
                        }
                    ],
                },
            ]
            # Only return matching batch pools
            filtered = []
            for m in matches:
                mc = dict(m)
                mc["foPools"] = [p for p in m["foPools"] if p["oddsType"] in ots]
                filtered.append(mc)
            return {"data": {"matches": filtered}}

        cli = HKJCFootballClient(page_size=25, max_pages=1, request_delay_sec=0.0, transport=_mock_transport)
        odds_map = _fetch_latest_hkjc_flat_odds_map(
            client=cli,
            known_teams_by_league={"AUS": {"Sydney FC", "Brisbane Roar FC"}, "E0": {"Arsenal", "Chelsea"}},
        )
        self.assertIn(("sydney", "brisbane roar"), odds_map)
        self.assertNotIn(("arsenal", "chelsea"), odds_map)  # InPlay excluded
        syd = odds_map[("sydney", "brisbane roar")]
        self.assertAlmostEqual(syd["H"], 1.54)
        self.assertAlmostEqual(syd["HT_H"], 2.00)
        self.assertAlmostEqual(syd["HT_D"], 2.28)
        self.assertAlmostEqual(syd["HT_OU_LINE"], 1.5)
        self.assertAlmostEqual(syd["HT_O"], 2.35)

    def test_fallback_disabled_by_default_and_rejects_predicted_xi_and_female(self) -> None:
        # 1. Default OFF
        self.assertFalse(is_lineup_fallback_enabled(None))
        fallback_calls = {"n": 0}

        def _should_not_be_called(url: str, timeout: float, hdrs=None):
            fallback_calls["n"] += 1
            return None, 403, "http_403"

        res_off = fetch_lineup_with_fallback(
            league="E0",
            date_str="2026-12-19",
            home_team="Arsenal",
            away_team="Chelsea",
            scoreboard_cache={},
            fallback_enabled=False,
            espn_http_fn=lambda url: {"events": []},
            fallback_http_fn=_should_not_be_called,
        )
        self.assertFalse(res_off["confirmed"])
        self.assertEqual(fallback_calls["n"], 0)

        # 2. Predicted XI MUST be rejected on both SofaScore and FotMob
        sf_predicted = {
            "confirmed": False,
            "home": {"formation": "4-3-3", "players": [{"substitute": False, "player": {"shortName": f"H{i}"}} for i in range(11)]},
            "away": {"formation": "4-4-2", "players": [{"substitute": False, "player": {"shortName": f"A{i}"}} for i in range(11)]},
        }
        p_sf = parse_sofascore_lineup(sf_predicted, event_meta={"homeTeam": {"name": "Arsenal"}, "awayTeam": {"name": "Chelsea"}})
        self.assertFalse(p_sf["confirmed"])
        self.assertEqual(p_sf["rejected_reason"], "predicted_or_unconfirmed")

        fm_predicted = {
            "content": {
                "lineup": {
                    "confirmed": False,
                    "lineupType": "predicted",
                    "homeTeam": {"formation": "4-3-3", "startingLineup": [{"name": f"H{i}"} for i in range(11)]},
                    "awayTeam": {"formation": "4-4-2", "startingLineup": [{"name": f"A{i}"} for i in range(11)]},
                }
            }
        }
        p_fm = parse_fotmob_lineup(fm_predicted, match_meta={"home_name": "Arsenal", "away_name": "Chelsea"})
        self.assertFalse(p_fm["confirmed"])
        self.assertEqual(p_fm["rejected_reason"], "predicted_or_unconfirmed")

        # 3. Female matches MUST be rejected even if confirmed == True
        sf_female = {
            "confirmed": True,
            "home": {"formation": "4-3-3", "players": [{"substitute": False, "player": {"shortName": f"H{i}"}} for i in range(11)]},
            "away": {"formation": "4-4-2", "players": [{"substitute": False, "player": {"shortName": f"A{i}"}} for i in range(11)]},
        }
        p_sf_w = parse_sofascore_lineup(
            sf_female,
            event_meta={
                "tournament": {"name": "A-League Women"},
                "homeTeam": {"name": "Sydney FC (W)", "gender": "F"},
                "awayTeam": {"name": "Brisbane Roar (W)", "gender": "F"},
            },
        )
        self.assertFalse(p_sf_w["confirmed"])
        self.assertEqual(p_sf_w["rejected_reason"], "gender_mismatch")

        fm_female = {
            "general": {"leagueName": "Women's Super League", "homeTeam": {"name": "Arsenal Women"}, "awayTeam": {"name": "Chelsea Women"}},
            "content": {
                "lineup": {
                    "confirmed": True,
                    "homeTeam": {"formation": "4-3-3", "startingLineup": [{"name": f"H{i}"} for i in range(11)]},
                    "awayTeam": {"formation": "4-4-2", "startingLineup": [{"name": f"A{i}"} for i in range(11)]},
                }
            },
        }
        p_fm_w = parse_fotmob_lineup(fm_female)
        self.assertFalse(p_fm_w["confirmed"])
        self.assertEqual(p_fm_w["rejected_reason"], "gender_mismatch")

    def test_circuit_breaker_trips_on_two_403_and_cascades_to_fotmob(self) -> None:
        sf_calls = {"n": 0}
        fm_calls = {"n": 0}
        timeouts_seen: list[float] = []

        def _mock_fallback_http(url: str, timeout: float, hdrs=None):
            timeouts_seen.append(timeout)
            if "sofascore.com" in url:
                sf_calls["n"] += 1
                return None, 403, "http_403"
            if "fotmob.com/api/matches" in url:
                fm_calls["n"] += 1
                return {
                    "leagues": [
                        {
                            "name": "Premier League",
                            "matches": [
                                {"id": 9991, "home": {"name": "Arsenal"}, "away": {"name": "Chelsea"}},
                            ],
                        }
                    ]
                }, 200, None
            if "fotmob.com/api/matchDetails" in url:
                fm_calls["n"] += 1
                return {
                    "general": {"leagueName": "Premier League", "homeTeam": {"name": "Arsenal"}, "awayTeam": {"name": "Chelsea"}},
                    "content": {
                        "lineup": {
                            "confirmed": True,
                            "homeTeam": {
                                "formation": "4-3-3",
                                "startingLineup": [{"name": f"HomeP{i}"} for i in range(1, 12)],
                                "unavailable": [],
                            },
                            "awayTeam": {
                                "formation": "4-2-3-1",
                                "startingLineup": [{"name": f"AwayP{i}"} for i in range(1, 12)],
                                "unavailable": [{"name": "Out1"}, {"name": "Out2"}, {"name": "Out3"}],
                            },
                        }
                    },
                }, 200, None
            return None, 404, "http_404"

        snap = _sample_snapshot()
        now = datetime(2026, 12, 19, 22, 0, tzinfo=HKT)
        updated, summary = update_snapshot_with_lineups(
            snap,
            now_hkt=now,
            minutes_before=90,
            hkjc_odds_map={},
            fetch_hkjc=False,
            fallback_enabled=True,
            espn_http_fn=lambda url: {"events": []},
            fallback_http_fn=_mock_fallback_http,
        )
        # SofaScore got 2 consecutive 403s (date + prev-date) -> circuit breaker tripped!
        self.assertEqual(sf_calls["n"], 2)
        self.assertTrue(summary["fallback_stats"]["sofascore"]["tripped"])
        self.assertEqual(summary["fallback_stats"]["sofascore"]["http_403"], 2)
        # Cascaded cleanly to FotMob and recorded source = "fotmob"
        self.assertEqual(summary["confirmed_count"], 1)
        self.assertEqual(summary["source_hits"], {"fotmob": 1})
        arsenal = next(f for f in updated["fixtures"] if f["analysis"]["home_team"] == "Arsenal")
        self.assertEqual(arsenal["lineup_meta"]["status"], "LINEUP_CONFIRMED")
        self.assertEqual(arsenal["lineup_meta"]["source"], "fotmob")
        self.assertTrue(all(t <= FALLBACK_HTTP_TIMEOUT_SEC for t in timeouts_seen))

        # Verify tripped breaker skips SofaScore completely (0 extra HTTP calls) on subsequent lookup
        breaker = FallbackCircuitBreaker(threshold=2)
        breaker.record_failure("sofascore", 403, "http_403")
        self.assertFalse(breaker.is_open("sofascore"))
        breaker.record_failure("sofascore", None, "timeout")
        self.assertTrue(breaker.is_open("sofascore"))


if __name__ == "__main__":
    unittest.main()
