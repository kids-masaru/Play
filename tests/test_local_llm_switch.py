"""GPUなしの定時処理でもローカルLLMを呼ばず、他の処理を続けることを確認する。"""

from datetime import datetime, timezone, timedelta
import io
import os
import sys
import unittest
from unittest.mock import patch

import pandas as pd

import local_ai_pipeline as pipeline
import playbook_predict as playbook
import update_battle_dashboard as dashboard
from utils.local_llm import local_llm_enabled


class LocalLLMSwitchTest(unittest.TestCase):
    def test_default_on_and_explicit_off(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(local_llm_enabled())
        for value, expected in (("on", True), ("", True), ("off", False), (" OFF ", False)):
            with patch.dict(os.environ, {"BOAT_LOCAL_LLM": value}):
                self.assertEqual(local_llm_enabled(), expected)

    def test_battle_skips_only_local_models(self):
        for switch, count in (("off", 0), ("on", 2)):
            with (
                patch.dict(os.environ, {"BOAT_LOCAL_LLM": switch}),
                patch.object(sys, "argv", ["update_battle_dashboard.py", "--no-push"]),
                patch.object(dashboard, "copy_sources"),
                patch.object(dashboard, "run_py") as run,
                patch.object(dashboard, "publish") as publish,
            ):
                dashboard.main()
            scripts = [call.args[0] for call in run.call_args_list]
            self.assertEqual(scripts.count("predict_gemma_ft.py"), count)
            for script in ("generate_codex_predictions.py", "generate_claude_predictions.py", "generate_gemini_predictions.py",
                           "generate_grok_predictions.py", "jev_shadow.py", "model_performance.py", "build_overview.py"):
                self.assertIn(script, scripts)
            publish.assert_called_once_with(no_push=True)

    def test_playbook_excludes_local_models_from_default_and_explicit_targets(self):
        with patch.dict(os.environ, {"BOAT_LOCAL_LLM": "off"}):
            for args in ([], ["--models", "codex,claude,gemma_ft,qwen_claude,qwen_grok_x"]):
                with (
                    patch.object(playbook, "load_input", return_value=(playbook.date.today().isoformat(), [])),
                    patch.object(playbook, "predict_model", side_effect=lambda key, *_a, **_kw: {"model_key": key, "status": "up_to_date"}) as predict,
                    patch("sys.stdout", new_callable=io.StringIO) as output,
                ):
                    self.assertEqual(playbook.main(args), 0)
                    self.assertEqual([call.args[0] for call in predict.call_args_list], ["codex", "claude"])
                    if args:
                        self.assertIn("[WARN] BOAT_LOCAL_LLM=off", output.getvalue())
            with patch.object(playbook, "load_input") as load:
                self.assertEqual(playbook.main(["--models", "gemma_ft"]), 0)
                load.assert_not_called()
            for model in ("gemma_ft", "qwen_claude", "qwen_grok_x"):
                with patch.object(playbook, "predict_local") as predict:
                    self.assertEqual(playbook.predict_model(model, "2026-12-20", [])["status"], "local_disabled")
                    predict.assert_not_called()

    def test_night_keeps_lightgbm_and_never_saves_empty_predictions_or_lessons(self):
        now = datetime.now(timezone(timedelta(hours=9)))
        day = (now + timedelta(days=1) if now.hour >= 18 else now).strftime("%Y-%m-%d")
        program = pd.DataFrame([{"Date": day, "ID": "race", "Lane": 1, "WinRate": 6.0}])
        with (
            patch.dict(os.environ, {"BOAT_LOCAL_LLM": "off"}),
            patch.object(pipeline, "load_data", side_effect=lambda path: program if path == pipeline.PROG_FILE else pd.DataFrame()),
            patch.object(pipeline, "load_lgb_model", return_value=object()),
            patch.object(pipeline, "load_lgb_model_2nd", return_value=None),
            patch.object(pipeline, "load_lgb_model_3rd", return_value=None),
            patch.object(pipeline, "build_race_features", return_value={}),
            patch.object(pipeline, "score_race_with_lgb", return_value=(1, [1, 0, 0, 0, 0, 0])) as score,
            patch.object(pipeline, "call_deepseek") as ollama,
            patch.object(pipeline, "save_data") as save,
            patch.object(pipeline.db, "insert_prediction") as prediction,
            patch.object(pipeline.db, "insert_reflection") as reflection,
        ):
            pipeline.run_predictions()
            pipeline.run_reflection()
        score.assert_called_once()
        ollama.assert_not_called()
        save.assert_not_called()
        prediction.assert_not_called()
        reflection.assert_not_called()


if __name__ == "__main__":
    unittest.main()
