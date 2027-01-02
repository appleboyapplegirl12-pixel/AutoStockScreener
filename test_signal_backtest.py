#!/usr/bin/env python3
"""Independent offline unit tests for scripts/backtest_us_options_signals.py
and US signalHistory persistence extensions (putRadar, direction/side, IV/HV, callFlowPct).
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import quant_analytics as qa
from scripts import backtest_us_options_signals as bt


def _import_screener_safely():
    """Import screener using real deps if available, or reuse test_us_options stdlib shim."""
    if "screener" in sys.modules:
        return sys.modules["screener"]
    try:
        import screener  # type: ignore

        return screener
    except ModuleNotFoundError:
        import test_us_options  # noqa: F401  # installs stdlib pandas/numpy/yfinance shims safely

        import screener  # type: ignore

        return screener


class TestSignalBacktest(unittest.TestCase):
    def test_empty_and_malformed_history_does_not_crash(self) -> None:
        report = bt.run_backtest({})
        self.assertEqual(report["summary"]["validSignals"], 0)
        self.assertEqual(report["overall"]["totalSignals"], 0)
        self.assertEqual(report["overall"]["horizons"]["1D"]["sampleCount"], 0)
        self.assertIsNone(report["overall"]["horizons"]["1D"]["expectancyPct"])
        self.assertEqual(report["overall"]["mfeMae"]["basis"], "unavailable")
        self.assertTrue(len(report["blindSpots"]) >= 1)

        noisy = {
            "meta": {"tradeDate": "2026-12-31"},
            "signalHistory": [
                None,
                "bad-row",
                {"ticker": "", "tradeDate": "2026-12-30", "entryClose": 100.0},
                {"ticker": "AAPL", "tradeDate": "not-a-date", "entryClose": 100.0},
                {
                    "ticker": "MSFT",
                    "tradeDate": "2026-12-30",
                    "source": "雷達二·機構大單",
                    "entryClose": float("nan"),
                    "latestClose": float("inf"),
                    "daysHeld": 1,
                },
            ],
        }
        rep2 = bt.run_backtest(noisy)
        self.assertEqual(rep2["summary"]["validSignals"], 1)
        self.assertEqual(rep2["summary"]["skippedInvalidRows"], 4)
        self.assertEqual(rep2["summary"]["missingEntryPriceCount"], 1)
        self.assertEqual(rep2["overall"]["realizedLatest"]["sampleCount"], 0)
        serialized = json.dumps(rep2, allow_nan=False)
        self.assertIn('"validSignals": 1', serialized)

    def test_missing_prices_and_insufficient_horizon_handled_safely(self) -> None:
        snapshot = {
            "meta": {"tradeDate": "2026-12-31"},
            "signalHistory": [
                {
                    "tradeDate": "2026-12-30",
                    "ticker": "NVDA",
                    "source": "雷達二·機構大單",
                    "direction": "LONG",
                    "side": "CALL",
                    "entryClose": 100.0,
                    "latestClose": None,
                    "daysHeld": 1,
                },
                {
                    "tradeDate": "2026-12-31",
                    "ticker": "AMD",
                    "source": "雷達三·小資OTM",
                    "direction": "LONG",
                    "side": "CALL",
                    "entryClose": None,
                    "latestClose": 150.0,
                    "daysHeld": 0,
                },
            ],
        }
        prices = {
            "NVDA": [
                {"date": "2026-12-30", "close": 100.0},
                {"date": "2026-12-31", "close": 104.0},
            ]
        }
        rep = bt.run_backtest(snapshot, external_prices=prices)
        r2 = rep["bySource"]["雷達二·機構大單"]
        self.assertEqual(r2["horizons"]["1D"]["sampleCount"], 1)
        self.assertAlmostEqual(r2["horizons"]["1D"]["expectancyPct"], 4.0, places=4)
        self.assertEqual(r2["horizons"]["3D"]["sampleCount"], 0)
        self.assertEqual(r2["horizons"]["5D"]["sampleCount"], 0)

        r3 = rep["bySource"]["雷達三·小資OTM"]
        self.assertEqual(r3["horizons"]["1D"]["sampleCount"], 0)
        self.assertEqual(r3["realizedLatest"]["sampleCount"], 0)

    def test_cross_day_trading_alignment_ohlc_mfe_mae_and_stratification(self) -> None:
        """Verifies cross-holiday 1D/3D/5D alignment, OHLC MFE/MAE, CALL vs PUT, and IV/HV + callFlow buckets."""
        snapshot = {
            "meta": {"tradeDate": "2026-12-31"},
            "signalHistory": [
                {
                    "tradeDate": "2026-12-23",
                    "ticker": "BRK.B",
                    "source": "雷達二·機構大單",
                    "direction": "LONG",
                    "side": "CALL",
                    "ivHvRatio": 0.92,
                    "callFlowPct": 72.5,
                    "entryClose": 100.0,
                    "detail": "2027-01-15 $105C (5.0x)",
                    "latestClose": 112.0,
                    "daysHeld": 8,
                },
                {
                    "tradeDate": "2026-12-23",
                    "ticker": "BEAR",
                    "source": "看跌異動雷達",
                    "direction": "SHORT",
                    "side": "PUT",
                    "ivHvRatio": 1.55,
                    "callFlowPct": 31.0,
                    "entryClose": 100.0,
                    "detail": "2027-01-15 $95P (4.0x)",
                    "latestClose": 90.0,
                    "daysHeld": 8,
                },
                {
                    "tradeDate": "2026-12-23",
                    "ticker": "FAIR1",
                    "source": "雷達三·小資OTM",
                    "direction": "LONG",
                    "side": "CALL",
                    "ivHvRatio": 1.25,
                    "callFlowPct": 50.0,
                    "entryClose": 100.0,
                    "detail": "2027-01-15 $105C ($1.20)",
                    "latestClose": 96.0,
                    "daysHeld": 8,
                },
            ],
        }
        # Wrapped --prices-json style + dot/hyphen alias (BRK-B matching BRK.B)
        prices_wrapped = {
            "prices": {
                "BRK-B": [
                    {"date": "2026-12-23", "close": 100.0, "high": 101.0, "low": 99.0},
                    {"date": "2026-12-24", "close": 102.0, "high": 103.0, "low": 98.0},   # +1D: +2%
                    {"date": "2026-12-28", "close": 97.0, "high": 100.0, "low": 95.0},    # +2D: MAE -5%
                    {"date": "2026-12-29", "close": 106.0, "high": 108.0, "low": 101.0},  # +3D: +6%
                    {"date": "2026-12-30", "close": 110.0, "high": 115.0, "low": 105.0},  # +4D: MFE +15%
                    {"date": "2026-12-31", "close": 112.0, "high": 113.0, "low": 109.0},  # +5D: +12%
                ],
                "BEAR": [
                    {"date": "2026-12-23", "close": 100.0},
                    {"date": "2026-12-24", "close": 98.0, "high": 104.0, "low": 97.0},    # +1D SHORT: +2%, MAE -4%
                    {"date": "2026-12-28", "close": 96.0, "high": 99.0, "low": 95.0},     # +2D
                    {"date": "2026-12-29", "close": 94.0, "high": 96.0, "low": 92.0},     # +3D SHORT: +6%
                    {"date": "2026-12-30", "close": 91.0, "high": 93.0, "low": 86.0},     # +4D MFE +14%
                    {"date": "2026-12-31", "close": 90.0, "high": 92.0, "low": 89.0},     # +5D SHORT: +10%
                ],
                "FAIR1": {
                    "2026-12-23": 100.0,
                    "2026-12-24": 99.0,   # +1D: -1%
                    "2026-12-28": 98.0,
                    "2026-12-29": 97.0,   # +3D: -3%
                    "2026-12-30": 95.0,
                    "2026-12-31": 96.0,   # +5D: -4%
                },
            }
        }

        rep = bt.run_backtest(snapshot, external_prices=prices_wrapped)
        self.assertEqual(rep["summary"]["explicitDirectionCoverage"], "3/3")
        self.assertEqual(rep["summary"]["explicitSideCoverage"], "3/3")
        self.assertEqual(rep["summary"]["putRadarHistoryCount"], 1)

        # Dot/hyphen alias BRK.B <-> BRK-B aligned cleanly
        long_grp = rep["bySource"]["雷達二·機構大單"]
        self.assertAlmostEqual(long_grp["horizons"]["1D"]["meanReturnPct"], 2.0, places=4)
        self.assertAlmostEqual(long_grp["horizons"]["3D"]["meanReturnPct"], 6.0, places=4)
        self.assertAlmostEqual(long_grp["horizons"]["5D"]["meanReturnPct"], 12.0, places=4)
        self.assertEqual(long_grp["mfeMae"]["basis"], "ohlc")
        self.assertAlmostEqual(long_grp["mfeMae"]["avgMfePct"], 15.0, places=4)
        self.assertAlmostEqual(long_grp["mfeMae"]["avgMaePct"], -5.0, places=4)

        # Stratified CALL vs PUT
        by_side = rep["stratified"]["bySide"]
        self.assertEqual(by_side["CALL"]["totalSignals"], 2)
        self.assertEqual(by_side["PUT"]["totalSignals"], 1)
        self.assertAlmostEqual(by_side["CALL"]["horizons"]["5D"]["expectancyPct"], 4.0, places=4)  # (+12 - 4)/2
        self.assertAlmostEqual(by_side["PUT"]["horizons"]["5D"]["expectancyPct"], 10.0, places=4)

        # Stratified IV/HV buckets
        by_iv = rep["stratified"]["byIvHvBucket"]
        self.assertEqual(by_iv["CHEAP (<1.10)"]["totalSignals"], 1)
        self.assertEqual(by_iv["FAIR (1.10-1.40)"]["totalSignals"], 1)
        self.assertEqual(by_iv["EXPENSIVE (>1.40)"]["totalSignals"], 1)
        self.assertEqual(by_iv["UNKNOWN (缺失)"]["totalSignals"], 0)

        # Stratified Call Flow buckets
        by_cf = rep["stratified"]["byCallFlowBucket"]
        self.assertEqual(by_cf["BULLISH (>=60%)"]["totalSignals"], 1)
        self.assertEqual(by_cf["NEUTRAL (40-60%)"]["totalSignals"], 1)
        self.assertEqual(by_cf["BEARISH (<=40%)"]["totalSignals"], 1)

    def test_positive_and_negative_expectancy_and_win_loss_ratio(self) -> None:
        pos = bt.compute_return_metrics([10.0, 8.0, -3.0, -1.0])
        self.assertEqual(pos["sampleCount"], 4)
        self.assertAlmostEqual(pos["winRatePct"], 50.0, places=2)
        self.assertAlmostEqual(pos["avgWinPct"], 9.0, places=4)
        self.assertAlmostEqual(pos["avgLossPct"], 2.0, places=4)
        self.assertAlmostEqual(pos["avgWinLossRatio"], 4.5, places=4)
        self.assertAlmostEqual(pos["profitFactor"], 4.5, places=4)
        self.assertAlmostEqual(pos["expectancyPct"], 3.5, places=4)

        neg = bt.compute_return_metrics([4.0, -6.0, -4.0, -2.0])
        self.assertEqual(neg["sampleCount"], 4)
        self.assertAlmostEqual(neg["winRatePct"], 25.0, places=2)
        self.assertAlmostEqual(neg["avgWinLossRatio"], 1.0, places=4)
        self.assertAlmostEqual(neg["profitFactor"], 0.3333, places=4)
        self.assertAlmostEqual(neg["expectancyPct"], -2.0, places=4)

        mixed = bt.compute_return_metrics([6.0, 0.0, -3.0])
        self.assertEqual(mixed["flatCount"], 1)
        self.assertAlmostEqual(mixed["expectancyPct"], 1.0, places=4)
        self.assertAlmostEqual(mixed["meanReturnPct"], 1.0, places=4)

    def test_screener_persists_put_radar_and_metadata_in_signal_history(self) -> None:
        """export_us_dashboard_snapshot persists putRadar + direction/side/ivHvRatio/callFlowPct safely."""
        screener = _import_screener_safely()

        existing_hist = [
            {
                "tradeDate": "2026-12-17",
                "ticker": "OLD1",
                "name": "Legacy Call",
                "source": "雷達二·機構大單",
                "entryClose": 50.0,
                "detail": "2027-01-15 $55C (3.0x)",
                "tvUrl": "https://www.tradingview.com/chart/?symbol=NASDAQ:OLD1",
            }
        ]
        cand = screener.StockCandidate(
            ticker="AAPL",
            display_code="AAPL",
            name="Apple",
            close=200.0,
            pct_change=3.2,
            vol_ratio=1.8,
            tv_url="https://www.tradingview.com/chart/?symbol=NASDAQ:AAPL",
            trade_date="2026-12-18",
        )
        profiles = {
            "AAPL": {
                "ticker": "AAPL",
                "name": "Apple",
                "close": 200.0,
                "pctChange": 3.2,
                "burstScore": 85,
                "tvUrl": "https://www.tradingview.com/chart/?symbol=NASDAQ:AAPL",
                "ivHvRatio": 1.02,
                "callFlowPct": 68.4,
                "unusualPuts": [],
            },
            "NVDA": {
                "ticker": "NVDA",
                "name": "NVIDIA",
                "close": 130.0,
                "pctChange": -2.1,
                "burstScore": 55,
                "tvUrl": "https://www.tradingview.com/chart/?symbol=NASDAQ:NVDA",
                "ivHvRatio": 1.15,
                "callFlowPct": 34.2,
                "unusualPuts": [
                    {
                        "side": "PUT",
                        "expiry": "2027-01-15",
                        "strike": 125.0,
                        "volOiRatio": 4.2,
                        "estNotional": 2_500_000.0,
                        "ivHvRatio": 1.18,
                    }
                ],
            },
            "BADPUT": {
                "ticker": "BADPUT",
                "name": "Missing Meta Put",
                "close": 80.0,
                "pctChange": -1.0,
                "burstScore": 45,
                "tvUrl": "https://www.tradingview.com/chart/?symbol=NASDAQ:BADPUT",
                "ivHvRatio": float("nan"),
                "callFlowPct": float("inf"),
                "unusualPuts": [
                    {
                        "side": "PUT",
                        "expiry": "2027-01-15",
                        "strike": 75.0,
                        "volOiRatio": 2.0,
                        "estNotional": 500_000.0,
                        "ivHvRatio": None,
                    }
                ],
            },
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(screener, "_load_existing_snapshot", return_value={"signalHistory": existing_hist}):
                payload = screener.export_us_dashboard_snapshot(
                    trade_date="2026-12-18",
                    scanned_count=500,
                    prefiltered_count=10,
                    part1_candidates=[cand],
                    radar2_items=[],
                    radar3_items=[],
                    ticker_profiles=profiles,
                    output_dir=tmpdir,
                    max_history_dates=30,
                )

            self.assertEqual(payload["meta"]["signalHistoryMaxDates"], 30)
            sh = payload["signalHistory"]
            by_key = {(r["tradeDate"], r["ticker"], r["source"]): r for r in sh}

            # Existing radar2 history preserved untouched
            self.assertIn(("2026-12-17", "OLD1", "雷達二·機構大單"), by_key)

            # Radar1 entry has explicit CALL/LONG + ivHvRatio + callFlowPct
            r1 = by_key[("2026-12-18", "AAPL", "雷達一·五維共振")]
            self.assertEqual(r1["direction"], "LONG")
            self.assertEqual(r1["side"], "CALL")
            self.assertAlmostEqual(r1["ivHvRatio"], 1.02, places=2)
            self.assertAlmostEqual(r1["callFlowPct"], 68.4, places=1)

            # putRadar entries persisted as 看跌異動雷達 with SHORT/PUT
            p1 = by_key[("2026-12-18", "NVDA", "看跌異動雷達")]
            self.assertEqual(p1["direction"], "SHORT")
            self.assertEqual(p1["side"], "PUT")
            self.assertAlmostEqual(p1["ivHvRatio"], 1.18, places=2)
            self.assertAlmostEqual(p1["callFlowPct"], 34.2, places=1)
            self.assertIn("$125P", p1["detail"])

            # Missing/NaN/Inf context falls back cleanly to None (never fabricated)
            p2 = by_key[("2026-12-18", "BADPUT", "看跌異動雷達")]
            self.assertEqual(p2["direction"], "SHORT")
            self.assertEqual(p2["side"], "PUT")
            self.assertIsNone(p2["ivHvRatio"])
            self.assertIsNone(p2["callFlowPct"])

            # Next day update_signal_history scores PUT drop as positive returnPct
            next_day = qa.update_signal_history(
                existing_history=sh,
                trade_date="2026-12-21",
                new_entries=[],
                latest_prices={"NVDA": 117.0, "AAPL": 210.0},
                max_dates=30,
            )
            nd_map = {(r["tradeDate"], r["ticker"], r["source"]): r for r in next_day}
            self.assertAlmostEqual(nd_map[("2026-12-18", "NVDA", "看跌異動雷達")]["returnPct"], 10.0, places=2)
            self.assertAlmostEqual(nd_map[("2026-12-18", "AAPL", "雷達一·五維共振")]["returnPct"], 5.0, places=2)

    def test_cli_with_prices_json_artifacts_gitignore_and_docs_guard(self) -> None:
        repo_root = Path(__file__).resolve().parent
        gitignore_lines = [
            ln.strip() for ln in (repo_root / ".gitignore").read_text(encoding="utf-8").splitlines()
        ]
        self.assertIn("/artifacts/", gitignore_lines)

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            inp = td_path / "sample.json"
            prices_file = td_path / "prices.json"
            inp.write_text(
                json.dumps(
                    {
                        "meta": {"tradeDate": "2026-12-31"},
                        "signalHistory": [
                            {
                                "tradeDate": "2026-12-23",
                                "ticker": "MSTR",
                                "source": "看跌異動雷達",
                                "direction": "SHORT",
                                "side": "PUT",
                                "ivHvRatio": 0.95,
                                "callFlowPct": 34.7,
                                "entryClose": 100.0,
                                "latestClose": 92.0,
                                "daysHeld": 8,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            prices_file.write_text(
                json.dumps(
                    {
                        "MSTR": [
                            {"date": "2026-12-23", "close": 100.0},
                            {"date": "2026-12-24", "close": 98.0, "high": 102.0, "low": 97.0},
                            {"date": "2026-12-28", "close": 96.0, "high": 99.0, "low": 95.0},
                            {"date": "2026-12-29", "close": 95.0, "high": 97.0, "low": 94.0},
                            {"date": "2026-12-30", "close": 93.0, "high": 95.0, "low": 90.0},
                            {"date": "2026-12-31", "close": 92.0, "high": 94.0, "low": 91.0},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            out_dir = td_path / "artifacts"
            with contextlib.redirect_stdout(io.StringIO()):
                rc = bt.main(
                    [
                        "--input",
                        str(inp),
                        "--prices-json",
                        str(prices_file),
                        "--output-dir",
                        str(out_dir),
                    ]
                )
            self.assertEqual(rc, 0)
            json_file = out_dir / "us_options_signal_backtest.json"
            md_file = out_dir / "us_options_signal_backtest.md"
            self.assertTrue(json_file.exists())
            self.assertTrue(md_file.exists())
            parsed = json.loads(json_file.read_text(encoding="utf-8"))
            put_stats = parsed["stratified"]["bySide"]["PUT"]
            self.assertEqual(put_stats["horizons"]["1D"]["sampleCount"], 1)
            self.assertAlmostEqual(put_stats["horizons"]["1D"]["expectancyPct"], 2.0, places=4)
            self.assertAlmostEqual(put_stats["horizons"]["3D"]["expectancyPct"], 5.0, places=4)
            self.assertAlmostEqual(put_stats["horizons"]["5D"]["expectancyPct"], 8.0, places=4)
            self.assertEqual(put_stats["mfeMae"]["basis"], "ohlc")
            self.assertAlmostEqual(put_stats["mfeMae"]["avgMfePct"], 10.0, places=4)
            self.assertAlmostEqual(put_stats["mfeMae"]["avgMaePct"], -2.0, places=4)
            md_text = md_file.read_text(encoding="utf-8")
            self.assertIn("CALL vs PUT", md_text)
            self.assertIn("IV/HV 估值分組", md_text)

        # Guard against accidentally writing into repo docs/
        with self.assertRaises(ValueError):
            bt._guard_output_dir(repo_root / "docs", repo_root)
        with self.assertRaises(ValueError):
            bt._guard_output_dir(repo_root / "docs" / "data", repo_root)


if __name__ == "__main__":
    unittest.main()
