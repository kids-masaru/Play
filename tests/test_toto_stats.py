"""toto統計モデルの時系列境界とElo・直接対戦を確認する。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import pandas as pd

TOTO_DIR = Path(__file__).resolve().parents[1] / "toto"
sys.path.insert(0, str(TOTO_DIR))

from predict_stats import StatsModel  # noqa: E402
from predict_gemini import recent_form  # noqa: E402


def match(date, home, away, hg, ag):
    result = "H" if hg > ag else "D" if hg == ag else "A"
    return {
        "date": date,
        "kickoff": "14:00",
        "home": home,
        "away": away,
        "home_goals": hg,
        "away_goals": ag,
        "result": result,
    }


class TotoStatsModelTest(unittest.TestCase):
    def setUp(self) -> None:
        self.past = [
            match("2025-01-01", "A", "B", 2, 0),
            match("2025-02-01", "B", "A", 1, 1),
            match("2025-03-01", "A", "B", 3, 1),
            match("2025-04-01", "C", "A", 0, 2),
            match("2025-05-01", "B", "C", 1, 0),
            match("2025-06-01", "A", "C", 2, 1),
            match("2025-07-01", "C", "B", 0, 0),
        ]

    def test_future_match_never_changes_earlier_prediction(self) -> None:
        target_date = "2025-08-01"
        base = StatsModel(min_games=2).fit(pd.DataFrame(self.past))
        with_future = StatsModel(min_games=2).fit(
            pd.DataFrame(self.past + [match("2025-12-01", "A", "B", 20, 0)])
        )
        p1 = base.predict("A", "B", target_date)
        p2 = with_future.predict("A", "B", target_date)
        for key in ("p_H", "p_D", "p_A", "league_avg_before", "elo_home", "elo_away"):
            self.assertAlmostEqual(p1[key], p2[key], places=12)

    def test_h2h_is_home_perspective_and_probabilities_sum_to_one(self) -> None:
        prediction = StatsModel(min_games=2).fit(pd.DataFrame(self.past)).predict(
            "A", "B", "2025-08-01"
        )
        self.assertEqual(prediction["h2h"]["games"], 3)
        self.assertEqual(prediction["h2h"]["home_wins"], 2)
        self.assertEqual(prediction["h2h"]["draws"], 1)
        self.assertAlmostEqual(
            prediction["p_H"] + prediction["p_D"] + prediction["p_A"], 1.0
        )
        self.assertEqual(prediction["method"], "poisson_elo_h2h_v2")

    def test_prompt_recent_form_excludes_target_day_and_future(self) -> None:
        frame = pd.DataFrame(
            self.past
            + [
                match("2025-08-01", "A", "B", 0, 9),
                match("2025-12-01", "A", "B", 0, 9),
            ]
        )
        form = recent_form(frame, "A", "2025-08-01", n=2)
        self.assertEqual(form, "勝勝")


if __name__ == "__main__":
    unittest.main()
