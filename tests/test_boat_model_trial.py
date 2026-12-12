import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from analysis import boat_model_trial as trial


RACE = "20261212_下関_8"
PICKS = ["1-2-3", "1-3-2", "2-1-3", "2-3-1", "3-1-2"]


class BoatModelTrialTest(unittest.TestCase):
    def test_prepare_sends_allowed_fields_only_and_checks_deadline(self):
        current = datetime(2026, 12, 12, 16, 0, tzinfo=trial.JST)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "daily_race_info.json").write_text(json.dumps({
                "date": "2026-12-12", "generated_at": "2026-12-12T09:44:37",
                "races": [{
                    "race_id": RACE, "date": "2026-12-12",
                    "boats": [{"lane": 1, "name": "private_name", "player_id": "private_id"}],
                    "ai_picks_codex": "should_not_send",
                }],
            }), encoding="utf-8")
            (root / "claude_learning_summary.json").write_text(json.dumps({
                "target_date": "2026-12-12", "model_key": "claude", "model_feedback": {"settled_count": 9},
            }), encoding="utf-8")
            with patch.object(trial, "PUBLIC", root), patch.object(trial, "now", return_value=current):
                _, prompt = trial.prepare("claude", {RACE: current + timedelta(minutes=9)})
                self.assertNotIn("private_name", prompt)
                self.assertNotIn("private_id", prompt)
                self.assertNotIn("should_not_send", prompt)
                self.assertIn('"settled_count":9', prompt)
                with self.assertRaisesRegex(ValueError, "締切"):
                    trial.prepare("claude", {RACE: current})

    def test_picks_keep_rank_and_reject_duplicates(self):
        row = {"race_id": RACE, "picks": PICKS, "explanation": "例"}
        self.assertEqual(trial.ordered_picks({"predictions": [row]}, {RACE}), {RACE: PICKS})
        self.assertEqual(trial.ordered_picks({"predictions": [row, row]}, {RACE}), {})

    def test_score_tracks_missing_models_on_the_full_denominator(self):
        with TemporaryDirectory() as folder:
            record = Path(folder) / "trial.json"
            record.write_text(json.dumps({
                "deadlines": {RACE: "2026-12-12T18:33:00+09:00"},
                "arms": {"control": {"picks": {RACE: PICKS}}, "challenger": {"picks": {}}},
            }), encoding="utf-8")
            with patch.object(trial, "load_results", return_value={
                RACE: {"date": "2026-12-12", "result": "1-2-3", "payout": 600},
            }):
                outcome = trial.score(record)
        self.assertEqual(outcome["settled"], 1)
        self.assertEqual(outcome["common"], 0)
        self.assertEqual(outcome["all_settled"]["control"]["roi_pct"], 120.0)
        self.assertEqual(outcome["all_settled"]["challenger"]["purchased_races"], 0)

    def test_trial_report_counts_repeated_race_once_for_the_same_pair(self):
        record = {
            "trial_version": trial.TRIAL_VERSION, "family": "claude",
            "input_sha256": "prompt", "schema_sha256": "same-schema",
            "deadlines": {RACE: "2026-12-12T18:33:00+09:00"},
            "arms": {
                "control": {"resolved_model": "sonnet", "picks": {RACE: PICKS}},
                "challenger": {"resolved_model": "opus", "picks": {RACE: PICKS[::-1]}},
            },
        }
        results = {RACE: {"result": PICKS[0], "date": "2026-12-12", "payout": 600}}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for stamp in (20261212, 20261213):
                (root / f"{stamp}T095000-claude.json").write_text(json.dumps(record), encoding="utf-8")
            got = trial.trial_report(root, results)
        self.assertEqual(len(got["runs"]), 2)
        pair = got["by_confirmed_pair"][0]
        self.assertEqual(pair["common"], 1)
        self.assertEqual(pair["five_pick_set_disagreements"], 0)
        self.assertEqual(pair["by_rank_both_predicted"]["1"]["disagreed_predictions"], 1)
        self.assertEqual(pair["by_rank_both_predicted"]["1"]["challenger"]["delta_yen_per_race"], -600)
