"""totoのモデル別自己フィードバックと対象回ガードを確認する。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TOTO_DIR = Path(__file__).resolve().parents[1] / "toto"
sys.path.insert(0, str(TOTO_DIR))

from model_feedback import load_model_feedback  # noqa: E402
from predict_claude import load_claude_schema  # noqa: E402
from predict_gemini import predict_round  # noqa: E402
from runtime_env import get_runtime_value  # noqa: E402


class TotoModelFeedbackTest(unittest.TestCase):
    def test_runtime_value_prefers_process_environment(self) -> None:
        with patch.dict(os.environ, {"TOTO_TEST_KEY": "present"}, clear=False):
            self.assertEqual(get_runtime_value("TOTO_TEST_KEY"), "present")

    def test_gemini_predicts_whole_round_with_one_api_call(self) -> None:
        matches = [
            {"date": "2026-11-07", "kickoff": "13:00", "home": "A", "away": "B"},
            {"date": "2026-11-07", "kickoff": "14:00", "home": "C", "away": "D"},
        ]
        round_data = {"kuji": {"toto": {"matches": matches}}}

        class FakeResponse:
            text = json.dumps(
                {
                    "predictions": [
                        {
                            "match_key": "2026-11-07|A|B",
                            "pick": "H",
                            "confidence": "高",
                            "reasoning": "ホーム優勢",
                        },
                        {
                            "match_key": "2026-11-07|C|D",
                            "pick": "A",
                            "confidence": "中",
                            "reasoning": "アウェイ優勢",
                        },
                    ]
                },
                ensure_ascii=False,
            )

        class FakeModel:
            def __init__(self) -> None:
                self.calls = 0

            def generate_content(self, prompt: str) -> FakeResponse:
                self.calls += 1
                self.prompt = prompt
                return FakeResponse()

        model = FakeModel()
        predictions = predict_round(round_data, None, model, feedback={})

        self.assertEqual(model.calls, 1)
        self.assertEqual([item["pick"] for item in predictions], ["H", "A"])
        self.assertIn("2026-11-07|A|B", model.prompt)
        self.assertIn("2026-11-07|C|D", model.prompt)

    def test_claude_schema_removes_only_draft_declaration(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            schema_path = Path(temp_dir) / "schema.json"
            schema_path.write_text(
                json.dumps(
                    {
                        "$schema": "https://json-schema.org/draft/2020-12/schema",
                        "type": "object",
                        "properties": {"predictions": {"type": "array"}},
                    }
                ),
                encoding="utf-8",
            )

            schema = load_claude_schema(schema_path)

            self.assertNotIn("$schema", schema)
            self.assertEqual(schema["type"], "object")
            self.assertIn("predictions", schema["properties"])

    def test_model_and_round_are_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir)
            match = {"date": "2026-08-30", "home": "A", "away": "B"}
            settled = {"results": [{**match, "actual": "H"}]}
            (data_dir / "settled_100.json").write_text(
                json.dumps(settled), encoding="utf-8"
            )
            (data_dir / "codex_round_100.json").write_text(
                json.dumps({"round": 100, "predictions": [{**match, "pick": "H"}]}),
                encoding="utf-8",
            )
            (data_dir / "claude_round_100.json").write_text(
                json.dumps({"round": 100, "predictions": [{**match, "pick": "A"}]}),
                encoding="utf-8",
            )
            # 対象回と同じ回は、settledファイルがあっても学習へ入れない。
            (data_dir / "codex_round_101.json").write_text(
                json.dumps({"round": 101, "predictions": [{**match, "pick": "H"}]}),
                encoding="utf-8",
            )
            (data_dir / "settled_101.json").write_text(
                json.dumps(settled), encoding="utf-8"
            )

            codex = load_model_feedback(data_dir, 101, "codex")
            claude = load_model_feedback(data_dir, 101, "claude")

            self.assertEqual(codex["settled_predictions"], 1)
            self.assertEqual(codex["hits"], 1)
            self.assertEqual(claude["settled_predictions"], 1)
            self.assertEqual(claude["hits"], 0)
            self.assertEqual(codex["recent_misses"], [])
            self.assertEqual(len(claude["recent_misses"]), 1)


if __name__ == "__main__":
    unittest.main()
