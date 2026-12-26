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

    def test_weather_track_parsers_and_specs(self) -> None:
        from weather_track import (
            classify_going_condition,
            evaluate_straight_wind_effect,
            get_course_spec,
            parse_hkjc_track_conditions_html,
            parse_hko_fnd,
            parse_hko_rhrread,
            parse_hko_warnsum,
            parse_open_meteo_race_window,
            penetrometer_to_going,
        )

        # Official HKJC course geometry
        st_c3 = get_course_spec("ST", "草地", "C+3")
        self.assertEqual(st_c3["width_m"], 18.3)
        self.assertEqual(st_c3["straight_m"], 430)
        hv_c = get_course_spec("HV", "草地", "C")
        self.assertEqual(hv_c["width_m"], 22.5)
        self.assertEqual(hv_c["straight_m"], 334)
        awt = get_course_spec("ST", "全天候跑道", "AWT")
        self.assertEqual(awt["straight_m"], 365)

        # Penetrometer thresholds
        self.assertEqual(penetrometer_to_going(2.42), "快地")
        self.assertEqual(penetrometer_to_going(2.70), "好至快地")
        self.assertEqual(penetrometer_to_going(2.88), "好地")
        self.assertEqual(penetrometer_to_going(3.15), "好至黏地")
        self.assertEqual(penetrometer_to_going(3.40), "黏地")
        self.assertEqual(penetrometer_to_going(3.70), "黏至軟地")

        # HKO parsers
        rhr = parse_hko_rhrread(
            {
                "temperature": {"data": [{"place": "沙田", "value": 24}, {"place": "跑馬地", "value": 25}]},
                "rainfall": {"data": [{"place": "沙田", "max": 3.5}, {"place": "灣仔", "max": 0.0}]},
                "humidity": {"data": [{"place": "香港天文台", "value": 82}]},
                "warningMessage": ["雷暴警告現正生效。"],
            },
            venue_code="ST",
        )
        self.assertEqual(rhr["temp_c"], 24.0)
        self.assertEqual(rhr["rain_1h_mm"], 3.5)
        self.assertEqual(rhr["humidity_pct"], 82.0)

        fnd = parse_hko_fnd(
            {
                "generalSituation": "一道低壓槽帶來驟雨",
                "weatherForecast": [
                    {
                        "forecastDate": "20261223",
                        "forecastWeather": "多雲，有幾陣驟雨。",
                        "forecastWind": "西南風4至5級。",
                        "forecastMintemp": {"value": 18},
                        "forecastMaxtemp": {"value": 23},
                        "PSR": "高",
                    }
                ],
            },
            target_date="2026-12-23",
        )
        self.assertEqual(fnd["psr"], "高")
        self.assertEqual(fnd["psr_rain_prob_est"], 75)

        warns = parse_hko_warnsum(
            {
                "WRAINA": {"name": "黃色暴雨警告信號", "code": "WRAINA", "actionCode": "ISSUE"},
                "WCOLD": {"name": "寒冷天氣警告", "code": "WCOLD", "actionCode": "CANCEL"},
            }
        )
        self.assertTrue(warns["has_rain_or_storm_warning"])
        self.assertEqual(len(warns["active_warnings"]), 1)

        # Open-Meteo race window & Sha Tin straight headwind vs tailwind
        om = parse_open_meteo_race_window(
            {
                "hourly": {
                    "time": [f"2026-12-23T{h:02d}:00" for h in range(24)],
                    "temperature_2m": [20.0] * 24,
                    "relative_humidity_2m": [85] * 24,
                    "precipitation_probability": [70 if 18 <= h <= 23 else 10 for h in range(24)],
                    "precipitation": [2.0 if 18 <= h <= 22 else 0.0 for h in range(24)],
                    "wind_speed_10m": [28.0] * 24,
                    "wind_direction_10m": [225.0] * 24,  # SW wind = headwind on ST straight
                }
            },
            meeting_date="2026-12-23",
            post_times=["19:15", "22:50"],
            venue_code="ST",
        )
        self.assertEqual(om["rain_prob_max_pct"], 70)
        self.assertAlmostEqual(om["rain_window_mm"], 10.0)
        self.assertEqual(om["wind_effect"], "直路逆風")
        self.assertEqual(om["wind_impact_level"], 2)

        tail = evaluate_straight_wind_effect("ST", 26.0, 45.0)
        self.assertEqual(tail["effect"], "直路順風")

        # HKJC Track Condition HTML parser
        html_sample = (
            "<div>草地跑道：好至黏地，度地儀指數 3.12。全天候跑道：濕慢地，硬度計指數 64.5。"
            "過去24小時雨量 18.5 毫米，灑水量 0 毫米。</div>"
        )
        hkjc = parse_hkjc_track_conditions_html(html_sample)
        self.assertEqual(hkjc["turf_going"], "好至黏地")
        self.assertEqual(hkjc["awt_going"], "濕慢地")
        self.assertAlmostEqual(hkjc["penetrometer"], 3.12)
        self.assertAlmostEqual(hkjc["clegg_hammer"], 64.5)
        self.assertAlmostEqual(hkjc["hkjc_rain_mm"], 18.5)

        # Going classification upgrades wetness when heavy rain is forecast
        gc = classify_going_condition("好地", surface="草地", rain_mm_window=12.0, has_rain_warning=True)
        self.assertEqual(gc["wetness_level"], 2)
        self.assertTrue(gc["is_affected_going"])

    def test_weather_track_model_integration_and_wet_guardrails(self) -> None:
        from weather_track import compile_weather_track_summary

        # Build history: Horse A won on 黏地 (proven wet), Horse B only ran on 好地 (unproven wet)
        hist_results = [
            {
                "date": "2026-11-10",
                "venue_code": "ST",
                "surface": "草地",
                "track": "C",
                "going": "黏地",
                "distance": 1400,
                "race_no": 1,
                "field_size": 12,
                "place": 1,
                "horse_name": "濕地專家",
                "brand_no": "W001",
                "jockey": "潘頓",
                "trainer": "蔡約翰",
                "draw": 3,
                "running_pos": "4 4 3 1",
                "win_odds": 4.0,
            },
            {
                "date": "2026-11-10",
                "venue_code": "ST",
                "surface": "草地",
                "track": "C",
                "going": "好地",
                "distance": 1400,
                "race_no": 2,
                "field_size": 12,
                "place": 1,
                "horse_name": "乾地霸王",
                "brand_no": "D001",
                "jockey": "潘頓",
                "trainer": "蔡約翰",
                "draw": 3,
                "running_pos": "1 1 1 1",
                "win_odds": 2.2,
            },
            {
                "date": "2026-11-24",
                "venue_code": "ST",
                "surface": "草地",
                "track": "C",
                "going": "好地",
                "distance": 1400,
                "race_no": 2,
                "field_size": 12,
                "place": 1,
                "horse_name": "乾地霸王",
                "brand_no": "D001",
                "jockey": "潘頓",
                "trainer": "蔡約翰",
                "draw": 2,
                "running_pos": "1 1 1 1",
                "win_odds": 2.0,
            },
        ]
        hstats = build_history_stats(hist_results)
        wt_wet = compile_weather_track_summary(
            venue_code="ST",
            meeting_date="2026-12-23",
            dominant_track="C",
            racecard_turf_going="黏地",
            hko_warnings={"active_warnings": [{"code": "WRAINA", "name": "黃色暴雨警告信號"}], "has_rain_or_storm_warning": True},
        )
        wet_race = {
            "race_no": 4,
            "race_name": "大雨泥濘讓賽",
            "post_time": "14:30",
            "venue": "沙田",
            "venue_code": "ST",
            "surface": "草地",
            "track": "C",
            "going": "黏地",
            "distance": 1400,
            "race_class": "第三班",
            "rating_band": "80-60",
            "runners": [
                {"horse_no": 1, "horse_name": "乾地霸王", "brand_no": "D001", "draw": 2, "weight": 128, "jockey": "潘頓", "trainer": "蔡約翰", "last6": ["1", "1", "2", "1"], "rating": 78, "rating_change": 0},
                {"horse_no": 2, "horse_name": "濕地專家", "brand_no": "W001", "draw": 3, "weight": 128, "jockey": "潘頓", "trainer": "蔡約翰", "last6": ["3", "2", "1", "4"], "rating": 75, "rating_change": 0},
                {"horse_no": 3, "horse_name": "普通甲", "brand_no": "N001", "draw": 8, "weight": 125, "jockey": "布文", "trainer": "呂健威", "last6": ["6", "7", "8", "5"], "rating": 68, "rating_change": -2},
                {"horse_no": 4, "horse_name": "普通乙", "brand_no": "N002", "draw": 10, "weight": 122, "jockey": "田泰安", "trainer": "告東尼", "last6": ["9", "8", "7", "6"], "rating": 65, "rating_change": -2},
            ],
        }
        res = analyze_race(wet_race, hstats, weather_track=wt_wet)
        self.assertEqual(res["track_profile"]["wetness_level"], 2)
        self.assertEqual(res["track_profile"]["width_m"], 21.3)

        by_name = {r["horse_name"]: r for r in res["runners"]}
        wet_tags = [t["text"] for t in by_name["濕地專家"]["tags"]]
        self.assertIn("🌧️ 變化地有實績", wet_tags)
        self.assertTrue(by_name["乾地霸王"]["is_wet_unproven"])

        # Anchor guardrail must flag storm warning & wet-unproven banker
        bk = res["recommendations"]["banker"]
        self.assertFalse(bk["is_safe_anchor"])
        self.assertTrue(any("暴雨／風暴警告" in x for x in bk["anchor_risk_flags"]))

    def test_post_race_snapshot_immutability_and_overwrite_guards(self) -> None:
        import tempfile
        from datetime import datetime, timedelta
        from post_race_review import HKT, load_all_prediction_snapshots, save_prediction_snapshot

        rc = load_racecard()
        rr = load_recent_results()
        analyzed_no_odds = analyze_full_meeting(rc, rr)
        mock_odds = build_dry_run_mock_odds(rc)
        analyzed_with_odds = enrich_meeting_with_live_odds(analyze_full_meeting(rc, rr), mock_odds)

        m_date = analyzed_no_odds["meeting"]["date"]
        r1_post_str = analyzed_no_odds["races"][0].get("post_time") or "18:40"
        r1_h, r1_m = (int(x) for x in r1_post_str.split(":"))
        r1_post_dt = datetime.strptime(m_date, "%Y-%m-%d").replace(hour=r1_h, minute=r1_m, tzinfo=HKT)
        pre_race_dt = r1_post_dt - timedelta(hours=4)

        with tempfile.TemporaryDirectory() as tmpdir:
            snap_dir = Path(tmpdir)

            # 1. Initial save without live odds
            r1 = save_prediction_snapshot(analyzed_no_odds, recent_results=[], snapshots_dir=snap_dir, now_hkt=pre_race_dt)
            self.assertTrue(r1["saved"])
            self.assertEqual(r1["reason"], "created")
            snaps = load_all_prediction_snapshots(snap_dir)
            self.assertEqual(len(snaps), 1)
            first_ts = snaps[0]["first_captured_at"]
            self.assertFalse(snaps[0]["live_odds_available"])

            # 2. Pre-race upgrade with live odds (before post time) preserves first_captured_at
            r2 = save_prediction_snapshot(
                analyzed_with_odds,
                recent_results=[],
                snapshots_dir=snap_dir,
                now_hkt=r1_post_dt - timedelta(hours=2),
            )
            self.assertTrue(r2["saved"])
            self.assertEqual(r2["reason"], "updated_pre_race")
            snaps2 = load_all_prediction_snapshots(snap_dir)
            self.assertTrue(snaps2[0]["live_odds_available"])
            self.assertEqual(snaps2[0]["first_captured_at"], first_ts)
            r1_banker_before = snaps2[0]["races"][0]["banker"]["horse_no"]

            # 3. Subsequent no-odds run must NOT downgrade live-odds snapshot
            r3 = save_prediction_snapshot(
                analyzed_no_odds,
                recent_results=[],
                snapshots_dir=snap_dir,
                now_hkt=r1_post_dt - timedelta(hours=1),
            )
            self.assertFalse(r3["saved"])
            self.assertEqual(r3["reason"], "preserved_existing_snapshot")
            snaps3 = load_all_prediction_snapshots(snap_dir)
            self.assertTrue(snaps3[0]["live_odds_available"])

            # 4. Mid-meeting after R1 post time: R1 is frozen even if incoming banker changes
            mutated = analyze_full_meeting(rc, rr)
            mutated = enrich_meeting_with_live_odds(mutated, mock_odds)
            mutated["races"][0]["recommendations"]["banker"]["horse_no"] = 99
            save_prediction_snapshot(
                mutated,
                recent_results=[],
                snapshots_dir=snap_dir,
                now_hkt=r1_post_dt + timedelta(minutes=10),
            )
            snaps4 = load_all_prediction_snapshots(snap_dir)
            self.assertTrue(snaps4[0]["races"][0]["locked"])
            self.assertEqual(snaps4[0]["races"][0]["banker"]["horse_no"], r1_banker_before)

            # 5. Once all races appear in recent_results, meeting is locked & never overwritten
            fake_settled = [
                {
                    "date": m_date,
                    "race_no": r["race_no"],
                    "place": idx,
                    "horse_name": h["horse_name"],
                    "brand_no": h.get("brand_no", ""),
                    "win_odds": 3.5,
                    "field_size": len(r["runners"]),
                }
                for r in rc["races"]
                for idx, h in enumerate(r["runners"], start=1)
            ]
            r5 = save_prediction_snapshot(
                mutated,
                recent_results=fake_settled,
                snapshots_dir=snap_dir,
                now_hkt=r1_post_dt + timedelta(hours=5),
            )
            self.assertFalse(r5["saved"])
            self.assertEqual(r5["reason"], "meeting_locked_settled")

            # 6. Fresh dir with already-settled meeting must not fabricate post-hoc snapshot
            snap_dir2 = Path(tmpdir) / "fresh"
            r6 = save_prediction_snapshot(
                analyzed_with_odds,
                recent_results=fake_settled,
                snapshots_dir=snap_dir2,
                now_hkt=r1_post_dt + timedelta(hours=5),
            )
            self.assertFalse(r6["saved"])
            self.assertEqual(r6["reason"], "meeting_already_settled_no_prior_snapshot")

    def test_post_race_settlement_metrics_tiers_ev_and_telegram(self) -> None:
        import json
        import tempfile
        from datetime import datetime, timedelta
        from post_race_review import (
            HKT,
            build_and_save_post_race_review,
            save_prediction_snapshot,
        )
        from telegram_notifier import build_post_race_review_messages

        rc = load_racecard()
        rr = load_recent_results()
        mock_odds = build_dry_run_mock_odds(rc)
        analyzed = enrich_meeting_with_live_odds(analyze_full_meeting(rc, rr), mock_odds)
        m_date = analyzed["meeting"]["date"]
        r1_post_str = analyzed["races"][0].get("post_time") or "18:40"
        r1_h, r1_m = (int(x) for x in r1_post_str.split(":"))
        pre_race_dt = datetime.strptime(m_date, "%Y-%m-%d").replace(hour=r1_h, minute=r1_m, tzinfo=HKT) - timedelta(hours=4)

        # Build realistic official results (without horse_no, matching data_fetcher.py schema):
        # Race 1: Banker wins (1st) and leg #1 finishes 2nd -> Win + Place + Q + QP all hit!
        # Remaining races: leg #1 wins (1st), Banker finishes 2nd -> Place + Q + QP hit, no Win.
        synthetic_results: list[dict[str, object]] = []
        for race in analyzed["races"]:
            rno = race["race_no"]
            runners = sorted(
                race["runners"],
                key=lambda x: x.get("blended_win_prob_norm") if x.get("blended_win_prob_norm") is not None else x.get("win_prob", 0.0),
                reverse=True,
            )
            bk_no = race["recommendations"]["banker"]["horse_no"]
            ordered = [r for r in runners if r["horse_no"] == bk_no] + [r for r in runners if r["horse_no"] != bk_no]
            if rno != 1 and len(ordered) >= 3:
                finish_order = [ordered[1], ordered[0], ordered[2], *ordered[3:]]
            else:
                finish_order = ordered
            for pla, runner in enumerate(finish_order, start=1):
                synthetic_results.append(
                    {
                        "date": m_date,
                        "venue_code": race.get("venue_code", "HV"),
                        "surface": race.get("surface", "草地"),
                        "track": race.get("track", "C"),
                        "going": "好地",
                        "distance": race.get("distance", 1200),
                        "race_no": rno,
                        "field_size": len(finish_order),
                        "place": pla,
                        "horse_name": runner["horse_name"],
                        "brand_no": runner.get("brand_no", ""),
                        "draw": runner.get("draw"),
                        "win_odds": runner.get("live_win_odds") or 5.0,
                    }
                )

        with tempfile.TemporaryDirectory() as tmpdir:
            snap_dir = Path(tmpdir) / "snapshots"
            out_json = Path(tmpdir) / "post_race_review.json"
            save_res = save_prediction_snapshot(
                analyzed,
                recent_results=[],
                snapshots_dir=snap_dir,
                now_hkt=pre_race_dt,
            )
            self.assertTrue(save_res["saved"])

            rev = build_and_save_post_race_review(
                recent_results=synthetic_results,
                snapshots_dir=snap_dir,
                output_path=out_json,
            )
            self.assertTrue(out_json.exists())
            parsed_file = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(parsed_file["latest_settled_date"], m_date)
            self.assertTrue(rev["has_settled_reviews"])

            cum = rev["cumulative"]
            n_races = len(analyzed["races"])
            self.assertEqual(cum["meetings_settled"], 1)
            self.assertEqual(cum["races_settled"], n_races)
            self.assertEqual(cum["banker_wins"], 1)
            self.assertEqual(cum["banker_places"], n_races)
            self.assertGreaterEqual(cum["banker_3legs_q_hits"], 1)
            self.assertEqual(cum["banker_3legs_qp_hits"], n_races)

            # Tier breakdown must sum to total settled races
            tier_total_races = sum(t["races"] for t in rev["tier_breakdown"])
            self.assertEqual(tier_total_races, n_races)

            # EV breakdown must cover matched runners
            ev_total_count = sum(e["count"] for e in rev["ev_breakdown"])
            self.assertGreater(ev_total_count, 0)

            # Daily review & Telegram message formatting
            self.assertEqual(len(rev["daily_reviews"]), 1)
            msgs = build_post_race_review_messages(
                dashboard_url="https://example.github.io/racing/",
                review_data=rev,
            )
            self.assertTrue(len(msgs) >= 1)
            joined = "\n".join(msgs)
            self.assertIn("HKJC 賽後檢討報告", joined)
            self.assertIn(m_date, joined)
            self.assertIn("#review", joined)

            # Settled snapshot should now be locked and repeated review runs should be idempotent (no noisy timestamp churn)
            locked_snap = json.loads(next(snap_dir.glob("*.json")).read_text(encoding="utf-8"))
            self.assertTrue(locked_snap.get("locked"))
            raw_before = out_json.read_text(encoding="utf-8")
            rev2 = build_and_save_post_race_review(
                recent_results=synthetic_results,
                snapshots_dir=snap_dir,
                output_path=out_json,
            )
            self.assertEqual(out_json.read_text(encoding="utf-8"), raw_before)
            self.assertEqual(rev2["generated_at"], rev["generated_at"])

    def test_hko_warning_classifier_tiers_and_no_false_downgrade(self) -> None:
        from weather_track import (
            classify_hko_warnings,
            compile_weather_track_summary,
            parse_hko_warnsum,
        )

        # 1. Strong Monsoon + Cold Weather (Chinese HKO warnsum) -> wet_track_risk MUST be False, strong_wind_advisory True
        monsoon_cold = parse_hko_warnsum(
            {
                "WMSGNL": {"name": "強烈季候風信號", "code": "WMSGNL", "actionCode": "ISSUE"},
                "WCOLD": {"name": "寒冷天氣警告", "code": "WCOLD", "actionCode": "ISSUE"},
            }
        )
        self.assertFalse(monsoon_cold["wet_track_risk"])
        self.assertFalse(monsoon_cold["has_rain_or_storm_warning"])
        self.assertTrue(monsoon_cold["strong_wind_advisory"])
        self.assertEqual(len(monsoon_cold["wet_warnings"]), 0)
        self.assertEqual(len(monsoon_cold["wind_warnings"]), 1)
        self.assertEqual(len(monsoon_cold["non_wet_warnings"]), 1)

        # 2. English bilingual non-wet + monsoon warnings -> wet_track_risk False
        en_non_wet = classify_hko_warnings(
            [
                "Strong Monsoon Signal",
                "Cold Weather Warning",
                "Very Hot Weather Warning",
                "Frost Warning",
                "Yellow Fire Danger Warning (Dry)",
            ]
        )
        self.assertFalse(en_non_wet["wet_track_risk"])
        self.assertTrue(en_non_wet["strong_wind_advisory"])
        self.assertEqual(len(en_non_wet["wind_warnings"]), 1)
        self.assertEqual(len(en_non_wet["non_wet_warnings"]), 4)

        # 3. Red Rainstorm / Signal No. 8 / Typhoon / Gale -> wet_track_risk MUST be True
        red_rain = parse_hko_warnsum(
            {"WRAINR": {"name": "紅色暴雨警告信號", "code": "WRAINR", "actionCode": "ISSUE"}}
        )
        self.assertTrue(red_rain["wet_track_risk"])
        self.assertTrue(red_rain["has_rain_or_storm_warning"])
        self.assertFalse(red_rain["strong_wind_advisory"])

        t8 = classify_hko_warnings(["八號東北烈風或暴風信號"])
        self.assertTrue(t8["wet_track_risk"])
        self.assertFalse(t8["strong_wind_advisory"])

        en_storm = classify_hko_warnings(["No. 8 Northeast Gale or Storm Signal", "Thunderstorm Warning"])
        self.assertTrue(en_storm["wet_track_risk"])
        self.assertEqual(len(en_storm["wet_warnings"]), 2)

        # 4. Mixed warnings -> accurately routed into wet_warnings, wind_warnings, non_wet_warnings
        mixed = parse_hko_warnsum(
            {
                "WMSGNL": {"name": "強烈季候風信號", "code": "WMSGNL", "actionCode": "ISSUE"},
                "WCOLD": {"name": "寒冷天氣警告", "code": "WCOLD", "actionCode": "ISSUE"},
                "WRAINR": {"name": "紅色暴雨警告信號", "code": "WRAINR", "actionCode": "ISSUE"},
                "WTCSGNL": {"name": "八號烈風或暴風信號", "code": "TC8NW", "actionCode": "CANCEL"},
            }
        )
        self.assertTrue(mixed["wet_track_risk"])
        self.assertTrue(mixed["strong_wind_advisory"])
        self.assertEqual(len(mixed["wet_warnings"]), 1)
        self.assertEqual(len(mixed["wind_warnings"]), 1)
        self.assertEqual(len(mixed["non_wet_warnings"]), 1)

        # 5. End-to-end model & live-odds check: Strong Monsoon + Cold on Good turf MUST NOT inflate wetness or downgrade safe anchor
        wt_monsoon_cold = compile_weather_track_summary(
            venue_code="ST",
            meeting_date="2026-12-26",
            dominant_track="A",
            racecard_turf_going="好地",
            hko_warnings=monsoon_cold,
        )
        self.assertEqual(wt_monsoon_cold["track"]["turf_wetness_level"], 0)
        self.assertEqual(wt_monsoon_cold["track"]["rain_alert"], "")
        self.assertFalse(wt_monsoon_cold["weather"]["wet_track_risk"])
        self.assertTrue(wt_monsoon_cold["weather"]["strong_wind_advisory"])

        dry_race = {
            "race_no": 1,
            "race_name": "清涼大風讓賽",
            "post_time": "13:00",
            "venue": "沙田",
            "venue_code": "ST",
            "surface": "草地",
            "track": "A",
            "going": "好地",
            "distance": 1400,
            "race_class": "第三班",
            "rating_band": "80-60",
            "runners": [
                {"horse_no": 1, "horse_name": "超班重心", "brand_no": "S001", "draw": 3, "weight": 124, "jockey": "潘頓", "trainer": "蔡約翰", "last6": ["2", "1", "2", "1"], "rating": 78, "rating_change": 2},
                {"horse_no": 2, "horse_name": "普通甲", "brand_no": "S002", "draw": 9, "weight": 130, "jockey": "田泰安", "trainer": "賀賢", "last6": ["6", "7", "8", "9"], "rating": 68, "rating_change": -2},
                {"horse_no": 3, "horse_name": "普通乙", "brand_no": "S003", "draw": 11, "weight": 130, "jockey": "艾兆禮", "trainer": "告東尼", "last6": ["8", "9", "10", "7"], "rating": 65, "rating_change": -2},
                {"horse_no": 4, "horse_name": "普通丙", "brand_no": "S004", "draw": 12, "weight": 130, "jockey": "布文", "trainer": "呂健威", "last6": ["10", "9", "8", "11"], "rating": 63, "rating_change": -2},
            ],
        }
        empty_hist = {"jockeys": {}, "trainers": {}, "combos": {}, "dominant_style": {}, "avg_late_gain": {}, "horse_runs": {}}
        res = analyze_race(dry_race, empty_hist, weather_track=wt_monsoon_cold)
        self.assertEqual(res["track_profile"]["wetness_level"], 0)
        self.assertFalse(res["track_profile"]["wet_track_risk"])
        self.assertTrue(res["track_profile"]["strong_wind_advisory"])
        self.assertEqual(res["competitiveness"], "重心分明")
        bk = res["recommendations"]["banker"]
        self.assertTrue(bk["is_safe_anchor"])
        self.assertEqual(bk["anchor_risk_flags"], [])

        # Live odds enrichment must also preserve is_safe_anchor under Strong Monsoon + Cold
        meeting_analyzed = {"meeting": {"date": "2026-12-26", "venue_code": "ST"}, "races": [res]}
        live_payload = {
            "fetched_at": "2026-12-26 11:00 HKT",
            "by_race": {
                1: {
                    "race_no": 1,
                    "available": True,
                    "sell_status": "SELLING",
                    "updated_at": "2026-12-26 11:00 HKT",
                    "win_odds": {1: 2.0, 2: 6.5, 3: 11.0, 4: 18.0},
                    "place_odds": {1: 1.2, 2: 2.3, 3: 3.5, 4: 5.0},
                    "hot_favs": [1],
                    "odds_drops": {},
                }
            },
        }
        enriched = enrich_meeting_with_live_odds(meeting_analyzed, live_payload)
        bk_live = enriched["races"][0]["recommendations"]["banker"]
        self.assertTrue(bk_live["is_safe_anchor"])
        self.assertEqual(bk_live["anchor_risk_flags"], [])


if __name__ == "__main__":
    unittest.main()
