import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from analysis import boat_rank_forward as forward


DAY = datetime.fromisoformat(forward.START).replace(hour=10, tzinfo=forward.JST)
DAY_TEXT = DAY.date().isoformat()
RACE_ID = f"{DAY:%Y%m%d}_下関_8"
PICKS = ("1-2-3", "1-3-2", "2-1-3")


class BoatRankForwardTest(unittest.TestCase):
    def test_official_schedule_keeps_cancelled_column_in_place(self):
        values = ["16:20", "中止", "17:00"] + ["--"] * 9
        cells = "".join(f"<td>{value}</td>" for value in values)
        schedule = forward.official_schedule(f"<table><tr><th>締切予定時刻</th>{cells}</tr></table>", DAY.date())
        self.assertEqual({number: time.strftime("%H:%M") for number, time in schedule.items()}, {1: "16:20", 3: "17:00"})

    def test_jev_requires_same_candidates_and_preserves_rank_ties(self):
        history = {
            (DAY_TEXT, RACE_ID, forward.STRATEGY_VERSION, "codex_raw"): {
                "created_at": (DAY - timedelta(minutes=1)).isoformat(),
                "raw_picks": [{"combo": pick} for pick in PICKS],
            },
            (DAY_TEXT, RACE_ID, forward.STRATEGY_VERSION, "codex_jev"): {
                "created_at": DAY.isoformat(), "historical_cutoff": (DAY - timedelta(days=1)).date().isoformat(),
                "decision_source": "jev", "experiment_version": "jev_pairing_v2",
                "question_version": forward.SELECTOR_QUESTION_VERSION,
                "resolved_model": forward.JEV_VERSION, "requested_model": "jev-latest",
                "candidate_snapshot": [{"combo": pick} for pick in PICKS],
                "answers": {"candidate": {"probabilities": {
                    "candidate_1_2_3": 0.4, "candidate_1_3_2": 0.1, "candidate_2_1_3": 0.1,
                }}},
            },
        }
        self.assertEqual(forward.jev_ranks(history, RACE_ID, DAY_TEXT, DAY, {"codex": PICKS})["codex"]["picks"],
                         [PICKS[0], None, None])
        self.assertEqual(forward.jev_ranks(history, RACE_ID, DAY_TEXT, DAY, {"codex": PICKS[::-1]}), {})
        self.assertEqual(forward.jev_ranks(history, RACE_ID, DAY_TEXT, DAY - timedelta(seconds=1), {"codex": PICKS}), {})

    def test_capture_fails_closed_and_never_overwrites_saved_predictions(self):
        late_id = f"{DAY:%Y%m%d}_下関_7"
        no_time_id = f"{DAY:%Y%m%d}_下関_9"
        race = {"date": DAY_TEXT, "venue": "下関", "r": 8, "race_id": RACE_ID,
                "ai_picks_codex": "1-2-3:100,1-3-2:100,2-1-3:100"}
        info = {"date": DAY_TEXT, "generated_at": (DAY - timedelta(minutes=1)).isoformat(), "races": [
            race, dict(race, race_id=late_id, r=7), dict(race, race_id=no_time_id, r=9),
        ]}
        with TemporaryDirectory() as folder:
            path = Path(folder) / "snapshot.json"
            with (
                patch.object(forward, "datetime", wraps=datetime) as clock,
                patch.object(forward, "fetch_schedule", return_value=("schedule", {7: DAY, 8: DAY + timedelta(hours=1)})),
                patch.object(forward, "load_history", return_value={}),
            ):
                clock.now.return_value = DAY
                forward.capture(path, info, {})
                race["ai_picks_codex"] = "6-5-4:100"
                forward.capture(path, info, {})
            snapshot = json.loads(path.read_text(encoding="utf-8"))
        targets = snapshot["targets"]
        self.assertEqual(targets[RACE_ID]["picks"]["codex"], list(PICKS))
        self.assertEqual(targets[late_id]["status"], "after_deadline")
        self.assertNotIn("picks", targets[late_id])
        self.assertEqual(targets[no_time_id]["status"], "unknown_deadline")

    def test_report_records_common_races_and_missing_predictions(self):
        captured = {
            "date": DAY_TEXT, "deadline": (DAY + timedelta(hours=1)).isoformat(), "status": "captured",
            "picks": {"codex": PICKS, "claude": PICKS, "gemini": tuple(reversed(PICKS))},
            "jev": {"codex": {"picks": [PICKS[0], PICKS[2], PICKS[1]]}},
        }
        missed = {"date": DAY_TEXT, "deadline": None, "status": "unknown_deadline"}
        got = forward.comparisons(
            {"A": captured, "B": missed},
            {key: {"date": DAY_TEXT, "result": PICKS[2], "payout": 600} for key in ("A", "B")},
        )
        self.assertEqual(got["settled"], 2)
        self.assertEqual(got["primary_common_races"], 1)
        self.assertEqual(got["primary_common"]["jev/codex/2"]["roi_pct"], 600.0)
        self.assertEqual(got["by_strategy"]["codex/2"]["all_settled"]["purchased_races"], 1)
        self.assertEqual(got["by_strategy"]["agree/gemini+claude/2"]["matched"], 1)
        self.assertEqual(got["primary_timeline"], [{"date": DAY_TEXT,
            "codex/1": -100, "codex/2": -100, "jev/codex/2": 500, "agree/gemini+claude/2": -100}])

    def test_queued_astra_selects_only_open_targets_and_stops_after_attempt(self):
        key = "20261213_下関_10"
        rows = {
            RACE_ID: {"status": "captured", "deadline": (DAY + timedelta(minutes=5)).isoformat()},
            key: {"status": "captured", "deadline": (DAY + timedelta(minutes=30)).isoformat()},
            "late": {"status": "after_deadline", "deadline": None},
        }
        with TemporaryDirectory() as folder:
            request = Path(folder) / "request.json"
            marker = Path(folder) / "attempt.json"
            request.write_text(json.dumps({"date": DAY_TEXT}), encoding="utf-8")
            with (
                patch.object(forward, "ASTRA_REQUEST", request),
                patch.object(forward, "ASTRA_ATTEMPT", marker),
                patch.object(forward, "run_model_trial") as run,
            ):
                forward.run_queued_astra(rows, DAY)
                self.assertEqual(run.call_args.args, ("codex", {key: DAY + timedelta(minutes=30)}))
                self.assertTrue(run.call_args.kwargs["live"])
                marker.touch()
                forward.run_queued_astra(rows, DAY)
                self.assertEqual(run.call_count, 1)
