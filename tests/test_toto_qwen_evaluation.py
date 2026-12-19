"""toto専用Qwen評価の出力解析と統計基準を確認する。"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parents[1] / "gemma_finetune"
sys.path.insert(0, str(EVAL_DIR))

from evaluate_qwen_toto import exact_mcnemar_p, parse_pick, stats_pick  # noqa: E402


class TotoQwenEvaluationTest(unittest.TestCase):
    def test_parse_pick_accepts_strict_json(self) -> None:
        self.assertEqual(parse_pick('{"pick":"D"}'), "D")
        self.assertEqual(parse_pick("A"), "A")

    def test_parse_pick_rejects_unrelated_text(self) -> None:
        self.assertIsNone(parse_pick("ホームが有利です"))

    def test_stats_pick_uses_largest_probability(self) -> None:
        instruction = json.dumps(
            {"stats_probability": {"H": 0.3, "D": 0.2, "A": 0.5}}
        )
        self.assertEqual(stats_pick(instruction), "A")

    def test_mcnemar_is_symmetric_and_detects_large_gap(self) -> None:
        self.assertEqual(exact_mcnemar_p(0, 0), 1.0)
        self.assertEqual(exact_mcnemar_p(3, 7), exact_mcnemar_p(7, 3))
        self.assertLess(exact_mcnemar_p(2, 20), 0.01)


if __name__ == "__main__":
    unittest.main()
