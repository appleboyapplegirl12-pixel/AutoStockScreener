"""Unit & integration tests for HKJC Racing Quant v2."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from backtester import run_walkforward_backtest
from hkjc_racing_odds import (
    HKJCRacingOddsClient,
    build_dry_run_mock_odds,
    enrich_meeting_with_live_odds,
    parse_race_pm_pools,
)
from data_fetcher import (
    _detect_current_race_no,
    _parse_jockey,
    _parse_lbw,
    _parse_race_class,
    _parse_rating_band,
    _parse_time_seconds,
    load_racecard,
    load_recent_results,
    parse_running_style_and_kick,
)
from models import (
    _detect_gear_signal,
    _discounted_harville_exotics,
    _discounted_harville_place_probs,
    _score_draw_bias,
    analyze_full_meeting,
    analyze_race,
    blend_with_market_odds,
    build_history_stats,
)


class TestDataFetcherParsers(unittest.TestCase):
    def test_race_class_prioritizes_numbered_class_over_cup(self) -> None:
        header = "第 5 場 - 香港高爾夫球會百週年紀念盃（讓賽） 第四班 - 1200米 - (60-40)"
        self.assertEqual(_parse_race_class(header), "第四班")
        self.assertEqual(_parse_race_class("香港盃 一級賽 2000米"), "一級賽")

    def test_rating_band_parsing(self) -> None:
        self.assertEqual(_parse_rating_band("評分: 60-40"), ("60-40", 60, 40))
        self.assertEqual(_parse_rating_band("第四班 - 1650米 - (60-40)"), ("60-40", 60, 40))
        self.assertEqual(_parse_rating_band("評分: 80+"), ("80+", None, 80))

    def test_lbw_parsing(self) -> None:
        self.assertEqual(_parse_lbw("-"), 0.0)
        self.assertAlmostEqual(_parse_lbw("鼻位") or 0, 0.05)
        self.assertAlmostEqual(_parse_lbw("短馬頭位") or 0, 0.1)
        self.assertAlmostEqual(_parse_lbw("頸位") or 0, 0.3)
        self.assertAlmostEqual(_parse_lbw("1/2") or 0, 0.5)
        self.assertAlmostEqual(_parse_lbw("1-1/4") or 0, 1.25)
        self.assertAlmostEqual(_parse_lbw("2-3/4") or 0, 2.75)

    def test_running_style_and_late_kick(self) -> None:
        # Mid-race mover to lead should be classified as 領放, not 居中
        style, kick = parse_running_style_and_kick("5 1 1 1 4", 12)
        self.assertEqual(style, "領放")
        self.assertLess(kick, 0.0)

        # Deep closer finishing fast
        style2, kick2 = parse_running_style_and_kick("11 11 10 2", 12)
        self.assertEqual(style2, "後上")
        self.assertGreater(kick2, 0.5)

    def test_jockey_claim_and_time(self) -> None:
        self.assertEqual(_parse_jockey("袁幸堯 (-7)"), ("袁幸堯", 7))
        self.assertAlmostEqual(_parse_time_seconds("2.17.73") or 0, 137.73)
        self.assertAlmostEqual(_parse_time_seconds("1:09.94") or 0, 69.94)

    def test_detect_current_race_no_handles_post_meeting_default_r9(self) -> None:
        class _FakeEl:
            def __init__(self, text: str) -> None:
                self._text = text

            def get_text(self, *_args: object, **_kwargs: object) -> str:
                return self._text

        class _FakeSoup:
            def __init__(self, text: str) -> None:
                self._el = _FakeEl(text)

            def select(self, _sel: str) -> list[_FakeEl]:
                return [self._el]

            def get_text(self, *_args: object, **_kwargs: object) -> str:
                return self._el._text

        self.assertEqual(_detect_current_race_no(_FakeSoup("第 9 場 - 海鵰讓賽 2026年12月16日")), 9)
        self.assertEqual(_detect_current_race_no(_FakeSoup("第 1 場 - 蒼鷺讓賽 2026年12月16日")), 1)


class TestRacingModelV2(unittest.TestCase):
    def test_draw_bias_tracks(self) -> None:
        # Sha Tin 1000m straight favors wide draw
        s_in, _ = _score_draw_bias("ST", "草地", "A", 1000, 1, 14)
        s_out, _ = _score_draw_bias("ST", "草地", "A", 1000, 14, 14)
        self.assertGreater(s_out, s_in)

        # Happy Valley C course amplifies inner draw advantage over A course
        hv_c_in, _ = _score_draw_bias("HV", "草地", "C", 1200, 1, 12)
        hv_a_in, _ = _score_draw_bias("HV", "草地", "A", 1200, 1, 12)
        self.assertGreater(hv_c_in, hv_a_in)

    def test_gear_signals(self) -> None:
        s1, tag1 = _detect_gear_signal("B1/TT")
        self.assertGreater(s1, 70.0)
        self.assertIn("B1", tag1 or "")
        s2, tag2 = _detect_gear_signal("B-/TT")
        self.assertGreater(s2, 55.0)
        self.assertIn("B-", tag2 or "")

    def test_discounted_harville_invariants(self) -> None:
        wp = [0.25, 0.18, 0.14, 0.11, 0.09, 0.07, 0.06, 0.05, 0.03, 0.02]
        pp = _discounted_harville_place_probs(wp, place_spots=3)
        self.assertEqual(len(pp), len(wp))
        self.assertAlmostEqual(sum(pp), 3.0, delta=0.08)
        for w, p in zip(wp, pp):
            self.assertGreaterEqual(p, w)

        runners = [
            {"horse_no": i + 1, "horse_name": f"H{i+1}", "win_prob": p}
            for i, p in enumerate(wp)
        ]
        qs, qps = _discounted_harville_exotics(runners, top_k=6)
        self.assertTrue(len(qs) > 0 and len(qps) > 0)
        # Quinella Place prob must be >= Quinella prob for the same top pair
        self.assertGreaterEqual(qps[0]["prob"], qs[0]["prob"])

    def test_class_dropper_and_effective_weight(self) -> None:
        race = {
            "race_no": 1,
            "venue": "跑馬地",
            "venue_code": "HV",
            "surface": "草地",
            "track": "C",
            "distance": 1200,
            "race_class": "第四班",
            "rating_band": "60-40",
            "runners": [
                {
                    "horse_no": 1,
                    "horse_name": "降班減磅馬",
                    "brand_no": "X001",
                    "draw": 2,
                    "weight": 132,
                    "claim": 7,
                    "jockey": "見習生",
                    "trainer": "練馬師A",
                    "rating": 60,
                    "rating_change": -2,
                    "last6": ["4", "5", "6"],
                    "days_since_last": 21,
                    "gear": "B1",
                },
                {
                    "horse_no": 2,
                    "horse_name": "普通馬",
                    "brand_no": "X002",
                    "draw": 11,
                    "weight": 132,
                    "claim": 0,
                    "jockey": "騎師B",
                    "trainer": "練馬師B",
                    "rating": 42,
                    "rating_change": 6,
                    "last6": ["10", "11", "9"],
                    "days_since_last": 100,
                    "gear": "",
                },
            ],
        }
        res = analyze_race(race, build_history_stats([]))
        top = res["runners"][0]
        self.assertEqual(top["horse_name"], "降班減磅馬")
        self.assertEqual(top["effective_weight"], 125)
        tag_texts = [t["text"] for t in top["tags"]]
        self.assertIn("降班着數", tag_texts)

    def test_full_meeting_and_walkforward_backtest(self) -> None:
        rc = load_racecard()
        rr = load_recent_results()
        analyzed = analyze_full_meeting(rc, rr)
        self.assertTrue(analyzed["ok"])
        self.assertEqual(len(analyzed["races"]), len(rc["races"]))
        for r in analyzed["races"]:
            wp_sum = sum(x["win_prob"] for x in r["runners"])
            self.assertAlmostEqual(wp_sum, 1.0, delta=0.01)
            self.assertIn(r["competitiveness"], ("重心分明", "形勢均勻", "混戰場次"))
            self.assertTrue(len(r["recommendations"]["qp_top"]) > 0)

        bt = run_walkforward_backtest(rr)
        self.assertTrue(bt["ok"])
        self.assertGreater(bt["summary"]["races_evaluated"], 0)
        # Pure model must beat naive uniform baseline in Log-Loss & Brier
        self.assertLess(bt["calibration"]["model_logloss"], bt["calibration"]["uniform_logloss"])
        self.assertLess(bt["calibration"]["model_brier"], bt["calibration"]["uniform_brier"])
        # Blended model + market must beat pure market odds on cached sample
        self.assertLess(bt["calibration"]["blended_logloss"], bt["calibration"]["market_logloss"])

    def test_blend_with_market_odds(self) -> None:
        runners = [{"horse_no": i, "win_prob": 0.1} for i in range(1, 11)]
        odds = {i: 8.5 for i in range(1, 11)}
        blended = blend_with_market_odds(runners, odds, model_weight=0.35)
        self.assertEqual(len(blended), 10)
        self.assertAlmostEqual(blended[1]["blended_prob"], 0.1, delta=0.01)

    def test_hkjc_racing_pm_pools_parser_and_enrichment(self) -> None:
        raw_resp = {
            "data": {
                "raceMeetings": [
                    {
                        "pmPools": [
                            {
                                "id": "WIN1",
                                "status": "SELLINGSTARTED",
                                "sellStatus": "SELLING",
                                "oddsType": "WIN",
                                "oddsLastUpdateTime": "2026-12-20T12:10:00+08:00",
                                "oddsNodes": [
                                    {"combString": "01", "oddsValue": "3.2", "hotFavourite": True, "oddsDropValue": 0},
                                    {"combString": "02", "oddsValue": "5.5", "hotFavourite": False, "oddsDropValue": 24},
                                    {"combString": "03", "oddsValue": "SCR", "hotFavourite": False, "oddsDropValue": 0},
                                    {"combString": "04", "oddsValue": "8.0", "hotFavourite": False, "oddsDropValue": 0},
                                    {"combString": "05", "oddsValue": "12.0", "hotFavourite": False, "oddsDropValue": 0},
                                ],
                            },
                            {
                                "id": "PLA1",
                                "status": "SELLINGSTARTED",
                                "sellStatus": "SELLING",
                                "oddsType": "PLA",
                                "oddsNodes": [
                                    {"combString": "01", "oddsValue": "1.5"},
                                    {"combString": "02", "oddsValue": "2.1"},
                                ],
                            },
                        ]
                    }
                ]
            }
        }
        parsed = parse_race_pm_pools(raw_resp, race_no=1)
        self.assertTrue(parsed["available"])
        self.assertEqual(parsed["win_odds"][1], 3.2)
        self.assertEqual(parsed["place_odds"][2], 2.1)
        self.assertNotIn(3, parsed["win_odds"])  # SCR skipped
        self.assertEqual(parsed["hot_favs"], [1])
        self.assertEqual(parsed["odds_drops"][2], 24.0)

        # End-to-end mock client + meeting enrichment
        rc = load_racecard()
        rr = load_recent_results()
        analyzed = analyze_full_meeting(rc, rr)
        mock_odds = build_dry_run_mock_odds(rc)
        enriched = enrich_meeting_with_live_odds(analyzed, mock_odds)
        self.assertTrue(enriched["live_odds_summary"]["available"])
        self.assertEqual(enriched["live_odds_summary"]["open_races"], len(rc["races"]))
        self.assertTrue(enriched["races"][0]["live_odds_meta"]["available"])

        # Client fail-fast on whitelist error
        calls = {"n": 0}
        def _wl(_p: object) -> dict[str, object]:
            calls["n"] += 1
            return {"errors": [{"message": "WHITELIST_ERROR"}]}
        cli = HKJCRacingOddsClient(max_retries=3, request_delay_sec=0.0, transport=_wl)
        res = cli.fetch_meeting_odds("2026-12-20", "ST", [1, 2, 3])
        self.assertEqual(calls["n"], 1)
        self.assertEqual(res["open_races"], 0)

    def test_v21_small_sample_shrinkage_and_anchor_guardrails(self) -> None:
        from models import _score_recent_form, analyze_race

        # 1-start winner ['1'] must shrink well below 99/90 ceiling and below proven 4-start form
        f1, c1, t1 = _score_recent_form(["1"])
        f4, c4, _ = _score_recent_form(["1", "2", "1", "3"])
        self.assertLess(f1, 86.0)
        self.assertLess(c1, 75.0)
        self.assertGreater(f4, f1)
        self.assertIn("僅跑1仗", t1)

        # Race with a 1-start top contender + 3 debutants must NOT be marked is_safe_anchor
        fake_race = {
            "race_no": 3,
            "race_name": "新馬混戰盃",
            "post_time": "13:30",
            "venue": "沙田",
            "venue_code": "ST",
            "surface": "草地",
            "track": "C+3",
            "distance": 1000,
            "race_class": "第四班",
            "rating_band": "60-40",
            "runners": [
                {"horse_no": 1, "horse_name": "一仗新星", "draw": 11, "weight": 133, "jockey": "潘頓", "trainer": "廖康銘", "last6": ["1"], "rating": 58, "rating_change": 8},
                {"horse_no": 2, "horse_name": "初出甲", "draw": 10, "weight": 126, "jockey": "蔡明紹", "trainer": "蔡約翰", "last6": [], "rating": 52, "rating_change": 0},
                {"horse_no": 3, "horse_name": "初出乙", "draw": 9, "weight": 126, "jockey": "田泰安", "trainer": "呂健威", "last6": [], "rating": 52, "rating_change": 0},
                {"horse_no": 4, "horse_name": "初出丙", "draw": 8, "weight": 126, "jockey": "布文", "trainer": "告東尼", "last6": [], "rating": 52, "rating_change": 0},
                {"horse_no": 5, "horse_name": "舊馬甲", "draw": 4, "weight": 122, "jockey": "艾兆禮", "trainer": "賀賢", "last6": ["5", "6", "7", "8"], "rating": 48, "rating_change": -2},
            ],
        }
        res = analyze_race(fake_race, {"jockeys": {}, "trainers": {}, "combos": {}, "dominant_style": {}, "avg_late_gain": {}, "horse_runs": {}})
        bk = res["recommendations"]["banker"]
        self.assertEqual(res["competitiveness"], "新馬混戰")
        self.assertFalse(bk["is_safe_anchor"])
        self.assertTrue(any("僅跑1仗" in x for x in bk["anchor_risk_flags"]))
        self.assertTrue(any("初出新馬" in x for x in bk["anchor_risk_flags"]))


if __name__ == "__main__":
    unittest.main()
