"""Unit tests for FootballAnalyzer EV risk controls, Parlay Anchor rules, Cup/Mismatch & Kelly discount."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from risk_controls import (
    assess_match_risk,
    calc_risk_adjusted_kelly_from_ev,
    enrich_market_risk,
    evaluate_parlay_anchor,
    select_best_value_bet,
)


class TestFootballRiskControls(unittest.TestCase):
    def test_high_odds_draw_at_13_and_18_flagged_and_never_parlay_anchor(self) -> None:
        mr = assess_match_risk("FA", elo_h=1780, elo_a=1480, xg_home=2.65, xg_away=0.55)
        self.assertTrue(mr["cup_or_mismatch_warning"])
        self.assertTrue(mr["is_cup"])
        self.assertTrue(mr["is_mismatch"])

        for odd, prob, imp in [(13.0, 0.18, 0.072), (18.0, 0.14, 0.052)]:
            ev = round(prob * odd - 1.0, 4)
            m = enrich_market_risk(
                {
                    "market": "1X2",
                    "selection": "D",
                    "label": "和局 (Draw)",
                    "model_prob": prob,
                    "implied_prob": imp,
                    "fair_odds": round(1.0 / prob, 2),
                    "book_odds": odd,
                    "ev": ev,
                },
                match_risk=mr,
            )
            self.assertTrue(m["high_odds_draw_or_longshot_warning"])
            self.assertTrue(m["is_draw_out_of_range"])
            self.assertTrue(m["kelly_discounted"])
            self.assertLessEqual(m["kelly_pct"], 1.0)
            self.assertTrue(len(m["risk_warnings"]) >= 2)

            pa = evaluate_parlay_anchor(m, {"is_volatile": False})
            self.assertFalse(pa["is_parlay_anchor"])
            self.assertTrue(len(pa["reject_reasons"]) >= 3)

    def test_longshot_and_prob_gap_extreme_ev_warning(self) -> None:
        # Away longshot @6.50 with +62.5% EV -> warning
        m1 = enrich_market_risk(
            {
                "market": "1X2",
                "selection": "A",
                "label": "客勝",
                "model_prob": 0.25,
                "implied_prob": 0.145,
                "fair_odds": 4.0,
                "book_odds": 6.50,
                "ev": 0.625,
            }
        )
        self.assertTrue(m1["high_odds_draw_or_longshot_warning"])
        self.assertTrue(m1["is_high_odds_longshot"])
        self.assertLessEqual(m1["kelly_pct"], 1.0)
        self.assertFalse(evaluate_parlay_anchor(m1, {"is_volatile": False})["is_parlay_anchor"])

        # Mid-odds @4.20 with >= 8% prob gap and EV > +50% -> warning
        m2 = enrich_market_risk(
            {
                "market": "1X2",
                "selection": "A",
                "label": "客勝",
                "model_prob": 0.37,
                "implied_prob": 0.22,
                "fair_odds": 2.70,
                "book_odds": 4.20,
                "ev": 0.554,
            }
        )
        self.assertTrue(m2["high_odds_draw_or_longshot_warning"])

    def test_configurable_draw_odds_interval(self) -> None:
        # Default [2.60, 4.50]: @3.40 draw with moderate +8.8% EV is within reasonable range
        m_ok = enrich_market_risk(
            {
                "market": "1X2",
                "selection": "D",
                "label": "和局 (Draw)",
                "model_prob": 0.32,
                "implied_prob": 0.28,
                "fair_odds": 3.12,
                "book_odds": 3.40,
                "ev": 0.088,
            }
        )
        self.assertFalse(m_ok["is_draw_out_of_range"])
        self.assertFalse(m_ok["high_odds_draw_or_longshot_warning"])
        # Still forbidden as Parlay Anchor
        self.assertFalse(evaluate_parlay_anchor(m_ok, {"is_volatile": False})["is_parlay_anchor"])

        # Custom tighter range [2.80, 3.80]: @4.10 draw flagged as out-of-range
        m_custom = enrich_market_risk(
            {
                "market": "1X2",
                "selection": "D",
                "label": "和局 (Draw)",
                "model_prob": 0.28,
                "implied_prob": 0.23,
                "fair_odds": 3.57,
                "book_odds": 4.10,
                "ev": 0.148,
            },
            settings={"draw_odds_min": 2.80, "draw_odds_max": 3.80},
        )
        self.assertTrue(m_custom["is_draw_out_of_range"])
        self.assertTrue(m_custom["high_odds_draw_or_longshot_warning"])

    def test_parlay_anchor_strict_conditions(self) -> None:
        # Passes ALL 4 criteria: prob 62% >= 55%, EV +8.5% >= +6%, non-volatile, odds 1.75 <= 3.20, non-draw
        good_home = enrich_market_risk(
            {
                "market": "1X2",
                "selection": "H",
                "label": "主勝",
                "model_prob": 0.62,
                "implied_prob": 0.56,
                "fair_odds": 1.61,
                "book_odds": 1.75,
                "ev": 0.085,
            }
        )
        self.assertTrue(evaluate_parlay_anchor(good_home, {"is_volatile": False})["is_parlay_anchor"])

        # Fails if Contrarian volatile
        self.assertFalse(evaluate_parlay_anchor(good_home, {"is_volatile": True})["is_parlay_anchor"])

        # Fails if EV < +6% (e.g. +4.5%)
        low_ev = dict(good_home, ev=0.045)
        self.assertFalse(evaluate_parlay_anchor(low_ev, {"is_volatile": False})["is_parlay_anchor"])

        # Fails if win prob < 55% (e.g. 50% @2.18 -> +9% EV, still not high-certainty parlay anchor)
        low_prob = enrich_market_risk(
            {
                "market": "1X2",
                "selection": "H",
                "label": "主勝",
                "model_prob": 0.50,
                "implied_prob": 0.44,
                "fair_odds": 2.00,
                "book_odds": 2.18,
                "ev": 0.09,
            }
        )
        self.assertFalse(evaluate_parlay_anchor(low_prob, {"is_volatile": False})["is_parlay_anchor"])

        # Passes low-risk AH line with non-loss >= 65% and eff_prob >= 54%, EV >= +6%
        good_ah = enrich_market_risk(
            {
                "market": "AH",
                "selection": "AH_H",
                "label": "讓球主 (-0.25)",
                "model_prob": 0.55,
                "implied_prob": 0.50,
                "fair_odds": 1.82,
                "book_odds": 1.96,
                "ev": 0.072,
                "ah_detail": {"p_win": 0.46, "p_half_win": 0.0, "p_push": 0.22},
            }
        )
        self.assertTrue(evaluate_parlay_anchor(good_ah, {"is_volatile": False})["is_parlay_anchor"])

    def test_best_value_bet_prefers_clean_over_inflated_draw(self) -> None:
        inflated_draw = enrich_market_risk(
            {
                "market": "1X2",
                "selection": "D",
                "label": "和局 (Draw)",
                "model_prob": 0.18,
                "implied_prob": 0.07,
                "fair_odds": 5.56,
                "book_odds": 13.0,
                "ev": 1.34,
            }
        )
        clean_home = enrich_market_risk(
            {
                "market": "1X2",
                "selection": "H",
                "label": "主勝",
                "model_prob": 0.62,
                "implied_prob": 0.55,
                "fair_odds": 1.61,
                "book_odds": 1.75,
                "ev": 0.085,
            }
        )
        best, flagged = select_best_value_bet([inflated_draw, clean_home])
        self.assertIsNotNone(best)
        self.assertEqual(best["selection"], "H")
        self.assertIsNotNone(flagged)
        self.assertEqual(flagged["selection"], "D")

    def test_high_odds_kelly_discount_and_cap(self) -> None:
        # Normal odds @2.00, EV +10% -> full Kelly = 10%, 1/4 Kelly = 2.5%, no discount
        s1, disc1, _ = calc_risk_adjusted_kelly_from_ev(ev=0.10, odds=2.00)
        self.assertFalse(disc1)
        self.assertAlmostEqual(s1, 0.025, places=5)

        # High odds @5.50 (>= 5.00), EV +20% -> full Kelly = 0.20/4.5 = 4.444%, 1/4 * 0.5x = 0.556%
        s2, disc2, note2 = calc_risk_adjusted_kelly_from_ev(ev=0.20, odds=5.50)
        self.assertTrue(disc2)
        self.assertAlmostEqual(s2, (0.20 / 4.5) * 0.25 * 0.50, places=5)
        self.assertIn("0.5x", note2)

        # High odds @6.00 with huge EV +90% -> strictly capped at 1.5% (or 1.0% when warned)
        s3, disc3, _ = calc_risk_adjusted_kelly_from_ev(ev=0.90, odds=6.00, high_odds_warning=False)
        self.assertTrue(disc3)
        self.assertAlmostEqual(s3, 0.015, places=5)

        s4, disc4, _ = calc_risk_adjusted_kelly_from_ev(ev=0.90, odds=6.00, high_odds_warning=True)
        self.assertTrue(disc4)
        self.assertAlmostEqual(s4, 0.010, places=5)

    def test_cup_and_mismatch_detection(self) -> None:
        # Balanced Premier League match -> no cup/mismatch warning
        normal = assess_match_risk("E0", elo_h=1620, elo_a=1575, xg_home=1.55, xg_away=1.25)
        self.assertFalse(normal["cup_or_mismatch_warning"])

        # Mismatched league match (Elo diff 210) -> warning
        mismatch = assess_match_risk("E0", elo_h=1760, elo_a=1550, xg_home=2.35, xg_away=0.95)
        self.assertTrue(mismatch["cup_or_mismatch_warning"])
        self.assertTrue(mismatch["is_mismatch"])
        self.assertIn("強弱懸殊", mismatch["note"])

        # Domestic cup even if Elo close -> warning
        cup = assess_match_risk("CDR", elo_h=1600, elo_a=1580, xg_home=1.40, xg_away=1.20)
        self.assertTrue(cup["cup_or_mismatch_warning"])
        self.assertTrue(cup["is_cup"])
        self.assertIn("國內盃賽", cup["note"])


if __name__ == "__main__":
    unittest.main()
