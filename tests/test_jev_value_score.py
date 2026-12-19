"""価値スコア4アームの確率校正・時系列・公平比較を確認する。"""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import jev_pairing_performance
import jev_shadow
import jev_value_score


def complete_odds() -> dict[str, float]:
    combos = []
    for first in range(1, 7):
        for second in range(1, 7):
            for third in range(1, 7):
                if len({first, second, third}) == 3:
                    combos.append(f"{first}-{second}-{third}")
    return {combo: 10.0 + index for index, combo in enumerate(combos)}


class ValueScoreTest(unittest.TestCase):
    def test_market_probability_uses_complete_book(self) -> None:
        market = jev_value_score.normalized_market_probabilities(complete_odds())
        self.assertEqual(len(market), 120)
        self.assertAlmostEqual(sum(market.values()), 1.0)

    def test_results_reject_same_day_and_future(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "results.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=["ID", "Date", "Result"])
                writer.writeheader()
                writer.writerow({"ID": "old", "Date": "2026-10-31", "Result": "1-2-3"})
                writer.writerow({"ID": "today", "Date": "2026-11-01", "Result": "1-2-3"})
            results = jev_value_score.load_results(path, "2026-11-01")
        self.assertEqual(set(results), {"old"})

    def test_score_state_standardizes_stake_and_prefers_positive_calibration(self) -> None:
        exact = jev_value_score.BucketStats(rows=100, hits=40, market_probability_sum=10.0)
        profile = jev_value_score.CalibrationProfile(
            exact={("le20", "gt75"): exact},
            support={},
            global_stats=exact,
            latest_result_date="2026-10-31",
            source_races=100,
        )
        state = {
            "race": {"race_id": "r1"},
            "agreement": {"active_model_count": 4},
            "data_quality": {},
            "candidates": [
                {
                    "combo": "1-2-3",
                    "model_count": 4,
                    "total_proposed_stake_yen": 500,
                }
            ],
        }
        odds = complete_odds()
        odds["1-2-3"] = 10.0
        scored = jev_value_score.score_state(state, odds, profile)
        candidate = scored["candidates"][0]
        self.assertEqual(candidate["total_proposed_stake_yen"], 100)
        self.assertEqual(candidate["original_proposed_stake_yen"], 500)
        self.assertGreater(candidate["calibrated_probability"], candidate["market_probability"])
        self.assertEqual(state["candidates"][0]["total_proposed_stake_yen"], 500)

    def test_value_arm_dry_run_never_calls_api(self) -> None:
        race = {
            "race_id": "r1",
            "date": "2026-11-01",
            "venue": "戸田",
            "r": 1,
            "boats": [],
            "odds_top": [],
            "ai_picks_gemini": "1-2-3:100",
            "ai_picks_grok": "1-2-3:100",
        }
        profile = jev_value_score.CalibrationProfile.empty()
        args = SimpleNamespace(dry_run=True, endpoint="", model="", timeout=1.0)
        arm = next(item for item in jev_shadow.PAIRING_ARMS if item["id"] == "value_score")
        record, called = jev_shadow.build_arm_record(
            race,
            {"latest_result_date": "2026-10-31"},
            {},
            {},
            arm,
            args,
            "",
            {"profile": profile, "odds_by_race": {"r1": complete_odds()}},
        )
        self.assertFalse(called)
        self.assertEqual(record["experiment_id"], "value_score")


class ValueExperimentReportTest(unittest.TestCase):
    def test_skips_remain_in_common_denominator(self) -> None:
        def row(race_id: str, profit: int, invest: int) -> dict:
            grade = {
                "invest": invest,
                "return": invest + profit if invest else 0,
                "profit": profit,
                "hit": profit > 0,
            }
            return {
                "race_id": race_id,
                "date": "2026-11-01",
                "forced_selected": grade,
                "action_selected": grade,
            }

        grouped = {
            "value_raw_control": [row("r1", -100, 100), row("r2", -100, 100)],
            "value_fixed_jev": [row("r1", 0, 0), row("r2", -100, 100)],
            "value_score": [row("r1", 0, 0), row("r2", 200, 100)],
            "value_score_jev": [row("r1", 0, 0), row("r2", 200, 100)],
        }
        report = jev_pairing_performance.build_value_experiment(grouped)
        self.assertEqual(report["common_graded_races"], 2)
        self.assertEqual(report["arms"]["value_score"]["graded_races"], 2)
        self.assertEqual(report["arms"]["value_score"]["purchased_races"], 1)
        self.assertEqual(
            report["profit_difference_vs_raw"]["value_score"]["mean_diff_yen"],
            200.0,
        )


if __name__ == "__main__":
    unittest.main()
