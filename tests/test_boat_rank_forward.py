import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from analysis import boat_rank_forward as forward
from analysis import boat_venue_motor as venue_motor


DAY = datetime.fromisoformat(forward.START).replace(hour=10, tzinfo=forward.JST)
DAY_TEXT = DAY.date().isoformat()
RACE_ID = f"{DAY:%Y%m%d}_下関_8"
PICKS = ("1-2-3", "1-3-2", "2-1-3")
ALTERNATE = "3-1-2"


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

    def test_venue_motor_saves_a_single_swap_before_deadline_and_never_rescores_it(self):
        day = datetime.fromisoformat(venue_motor.START).replace(hour=10, tzinfo=forward.JST)
        deadline = day + timedelta(hours=1)
        picks = {"codex": PICKS, "gemini": (PICKS[0], PICKS[2], ALTERNATE),
                 "claude": (PICKS[2], ALTERNATE, PICKS[1])}
        entry = {"picks": picks, "deadline": deadline.isoformat(), "status": "captured"}
        targets = {RACE_ID: entry}
        boats = {lane: (0, 0.12 if lane == "3" else 0) for lane in "123456"}
        with (
            patch.object(forward, "datetime", wraps=datetime) as clock,
            patch.object(forward, "load_results", return_value={}),
            patch.object(venue_motor, "context_for_day", return_value={RACE_ID: boats}) as contexts,
        ):
            clock.now.side_effect = [day, deadline, day, day, day]
            self.assertFalse(forward.capture_venue_motor(targets, venue_motor.START, {}))
            self.assertNotIn("venue_motor", entry)
            self.assertTrue(forward.capture_venue_motor(targets, venue_motor.START, {}))
            boats["3"] = (0, -1)
            self.assertFalse(forward.capture_venue_motor(targets, venue_motor.START, {}))
            self.assertEqual(contexts.call_count, 2)
        self.assertEqual(entry["venue_motor"]["baseline"], PICKS[1:])
        self.assertEqual(entry["venue_motor"]["challenger"], (ALTERNATE, PICKS[1]))

    def test_venue_motor_context_uses_history_but_never_the_target_days_result(self):
        yesterday = "20261217_下関_8"
        today = "20261218_下関_8"
        with TemporaryDirectory() as folder:
            path = Path(folder) / "cards.csv"
            path.write_text("Date,ID,Lane,PlayerID,Motor\n" + "".join(
                f"{day},{key},{lane},{4100 + lane},{20 + lane}\n"
                for day, key in (("2026-12-17", yesterday), (venue_motor.START, today)) for lane in range(1, 7)
            ), encoding="utf-8")
            results = {yesterday: {"date": "2026-12-17", "payout": 500, "result": PICKS[0]}}
            expected = venue_motor.context_for_day(path, venue_motor.START, {today}, results)
            results[today] = {"date": venue_motor.START, "payout": 800, "result": "6-5-4"}
            self.assertEqual(venue_motor.context_for_day(path, venue_motor.START, {today}, results), expected)
        self.assertGreater(expected[today]["1"][0], 0)
        self.assertGreater(expected[today]["1"][1], 0)
        self.assertLess(expected[today]["6"][1], 0)

    def test_venue_motor_history_includes_day_45_and_excludes_day_46(self):
        day = datetime.fromisoformat(venue_motor.START)
        dates = [day - timedelta(days=offset) for offset in (46, 45, 0)]
        old, edge, today = (f"{d:%Y%m%d}_下関_8" for d in dates)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "cards.csv"
            path.write_text("Date,ID,Lane,PlayerID,Motor\n" + "".join(
                f"{d.date()},{key},{lane},{4100 + lane},{20 + lane + offset}\n"
                for d, key, offset in zip(dates, (old, edge, today), (0, 1, 0), strict=True)
                for lane in range(1, 7)
            ), encoding="utf-8")
            results = {key: {"date": d.date().isoformat(), "payout": 500, "result": PICKS[0]}
                       for d, key in zip(dates[:2], (old, edge), strict=True)}
            context = venue_motor.context_for_day(path, venue_motor.START, {today}, results)
        self.assertGreater(context[today]["1"][0], 0)
        self.assertEqual(context[today]["1"][1], 0)
        self.assertGreater(context[today]["2"][1], context[today]["5"][1])

    def test_venue_motor_removes_the_same_high_payout_races_from_both_arms(self):
        pair = {"version": venue_motor.VERSION, "baseline": PICKS[1:], "challenger": (ALTERNATE, PICKS[1])}
        targets = {key: {"date": venue_motor.START, "status": "captured", "venue_motor": pair} for key in "ABCDEF"}
        outcomes = ((ALTERNATE, 5000), (PICKS[2], 4000), (PICKS[1], 600),
                    (ALTERNATE, 500), (PICKS[0], 400))
        results = {key: {"result": combo, "payout": payout} for key, (combo, payout) in zip("ABCDE", outcomes, strict=True)}
        result = venue_motor.report(targets, list(results), results)
        self.assertEqual((result["saved"], result["settled"], result["changed"]), (6, 5, 5))
        self.assertEqual((result["gained_hits"], result["lost_hits"]), (2, 1))
        self.assertEqual((result["baseline"]["roi_pct"], result["challenger"]["roi_pct"]), (460.0, 610.0))
        self.assertEqual((result["baseline_stress_roi_pct"], result["challenger_stress_roi_pct"]), (0.0, 125.0))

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
