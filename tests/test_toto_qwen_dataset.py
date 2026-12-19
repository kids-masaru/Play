"""toto専用Qwen教材の時系列分割と入力・正解分離を確認する。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import pandas as pd

TOTO_DIR = Path(__file__).resolve().parents[1] / "toto"
sys.path.insert(0, str(TOTO_DIR))

from build_qwen_dataset import balance_training_rows, build_examples, split_name  # noqa: E402


class TotoQwenDatasetTest(unittest.TestCase):
    def test_chronological_split_is_fixed(self) -> None:
        self.assertEqual(split_name("2023-12-31"), "train_2018_2023")
        self.assertEqual(split_name("2024-06-01"), "validation_2024")
        self.assertEqual(split_name("2025-06-01"), "holdout_2025")
        self.assertEqual(split_name("2026-06-01"), "final_holdout_2026")

    def test_actual_result_exists_only_in_assistant_output(self) -> None:
        rows = []
        for year, result, goals in (
            (2018, "H", (2, 0)),
            (2019, "D", (1, 1)),
            (2020, "A", (0, 1)),
            (2024, "H", (3, 0)),
            (2025, "D", (2, 2)),
            (2026, "A", (0, 2)),
        ):
            rows.append(
                {
                    "season": str(year),
                    "league": "J1",
                    "date": f"{year}-01-01",
                    "kickoff": "14:00",
                    "home": "A",
                    "away": "B",
                    "home_goals": goals[0],
                    "away_goals": goals[1],
                    "result": result,
                }
            )
        datasets = build_examples(pd.DataFrame(rows))
        sample = datasets["validation_2024"][0]
        instruction = json.loads(sample["instruction"])
        answer = json.loads(sample["output"])
        self.assertNotIn("result", instruction)
        self.assertNotIn("pick", instruction)
        self.assertEqual(answer, {"pick": "H"})
        self.assertEqual(len(datasets["holdout_2025"]), 1)
        self.assertEqual(len(datasets["final_holdout_2026"]), 1)

    def test_same_day_result_is_not_used_as_recent_form(self) -> None:
        rows = [
            {
                "season": "2023",
                "league": "J1",
                "date": "2023-12-01",
                "kickoff": "14:00",
                "home": "A",
                "away": "B",
                "home_goals": 1,
                "away_goals": 0,
                "result": "H",
            },
            {
                "season": "2024",
                "league": "J1",
                "date": "2024-01-01",
                "kickoff": "12:00",
                "home": "A",
                "away": "C",
                "home_goals": 2,
                "away_goals": 0,
                "result": "H",
            },
            {
                "season": "2024",
                "league": "J1",
                "date": "2024-01-01",
                "kickoff": "18:00",
                "home": "A",
                "away": "D",
                "home_goals": 0,
                "away_goals": 1,
                "result": "A",
            },
        ]
        datasets = build_examples(pd.DataFrame(rows))
        first = json.loads(datasets["validation_2024"][0]["instruction"])
        second = json.loads(datasets["validation_2024"][1]["instruction"])
        self.assertEqual(first["home_recent_form"], "W")
        self.assertEqual(second["home_recent_form"], "W")

    def test_balanced_training_rows_equalizes_three_classes(self) -> None:
        rows = []
        for label, count in (("H", 3), ("D", 1), ("A", 2)):
            for index in range(count):
                rows.append(
                    {
                        "instruction": "{}",
                        "output": json.dumps({"pick": label}),
                        "match_id": f"{label}-{index}",
                    }
                )
        balanced = balance_training_rows(rows)
        counts = {
            label: sum(json.loads(row["output"])["pick"] == label for row in balanced)
            for label in ("H", "D", "A")
        }
        self.assertEqual(counts, {"H": 3, "D": 3, "A": 3})


if __name__ == "__main__":
    unittest.main()
