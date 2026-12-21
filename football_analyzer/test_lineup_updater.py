"""Unit tests for pre-kickoff lineup updater, pre/post diff, LINEUP_UNCONFIRMED fallback, and idempotency."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from lineup_updater import (
    HKT,
    compute_snapshot_semantic_hash,
    is_within_lineup_window,
    parse_espn_summary_lineup,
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


if __name__ == "__main__":
    unittest.main()
