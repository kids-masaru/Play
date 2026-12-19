import unittest
from pathlib import Path
from unittest.mock import patch

from analysis import review_prediction_research as review


class PredictionResearchTest(unittest.TestCase):
    def test_saved_ranking_ignores_abstain_and_rejects_tie_and_missing_score(self):
        probabilities = {"no_candidate": 0.6, "candidate_1_2_3": 0.25, "candidate_1_3_2": 0.15}
        record = {
            "candidate_snapshot": [{"combo": "1-2-3"}, {"combo": "1-3-2"}],
            "answers": {"candidate": {"probabilities": probabilities}},
        }
        self.assertEqual(review.saved_choice_ranking(record), ("1-2-3", 0.1))
        probabilities["candidate_1_3_2"] = 0.25
        self.assertIsNone(review.saved_choice_ranking(record))
        del probabilities["candidate_1_3_2"]
        self.assertIsNone(review.saved_choice_ranking(record))

    def test_common_five_excludes_a_partial_model_and_uses_stored_market_odds(self):
        from itertools import permutations

        combos = ["-".join(combo) for combo in permutations("123456", 3)]
        picks = ", ".join(f"{combo}:100" for combo in combos[:5])
        rows = {key: picks for key in review.MODEL_LABELS}
        predictions = {"20261211_A_1": rows, "20261211_A_2": {**rows, "stakes_gemini": "1-2-3:100"}}
        results = {race_id: {"result": "1-2-3", "payout": 600, "date": "2026-12-11"} for race_id in predictions}
        odds = {combo: 2 + i for i, combo in enumerate(combos)}
        with patch.object(review, "load_odds_maps", return_value={race_id: odds for race_id in results}):
            report = review.model_review(predictions, results, "2026-12-11", "2026-12-11", Path("unused"))
        self.assertEqual(report["observed_target_races"], 2)
        self.assertEqual(report["common_races"], 1)
        self.assertEqual(report["complete_five_pick_counts"]["stakes_gemini"], 1)
        self.assertEqual(report["models"]["stakes_codex"]["roi_pct"], 120.0)
        self.assertEqual(report["market_vs_codex"]["market"]["graded_races"], 2)

    def test_runner_up_uses_same_races_and_excludes_ties(self):
        day = "2026-12-11"
        group = ("codex_jev", "jev-1.14.0", "selector")
        results = {
            race_id: {"date": day, "result": "1-3-2", "payout": 250}
            for race_id in ("A", "B")
        }
        rows = [(race_id, "1-2-3", "1-2-3", 0.2, None) for race_id in results]
        history = {}
        for race_id, third_score in (("A", 0.1), ("B", 0.2)):
            history[(day, race_id, review.STRATEGY_VERSION, "codex_raw")] = {
                "raw_picks": [{"combo": "1-2-3"}, {"combo": "2-1-3"}],
            }
            history[(day, race_id, review.STRATEGY_VERSION, group[0])] = {
                "candidate_snapshot": [{"combo": combo} for combo in ("1-2-3", "1-3-2", "2-1-3")],
                "answers": {"candidate": {"probabilities": {
                    "no_candidate": 0.8, "candidate_1_2_3": 0.4,
                    "candidate_1_3_2": 0.2, "candidate_2_1_3": third_score,
                }}},
            }
        with patch.object(review, "jev_cohorts", return_value=({group: rows}, {})):
            outcome = review.jev_review(history, results)
        report = outcome["groups"]["/".join(group)]["runner_up_exploratory"]["abstained"]
        self.assertEqual(report["baseline"]["graded_races"], 1)
        self.assertEqual(report["jev_top1"]["graded_races"], 1)
        self.assertEqual(report["jev_top2_only"]["roi_pct"], 250.0)
        self.assertEqual(report["compared_with_raw_second"]["raw_second"]["roi_pct"], 0.0)
        self.assertEqual(report["compared_with_raw_second"]["jev_second"]["delta_yen_per_race"], 250.0)

    def test_toto_deduplicates_matches_and_excludes_future_and_mini_views(self):
        match = {"date": "2026-12-11", "home": "A", "away": "B", "result": "H", "stats": {"pick": "H"}}
        match.update({key: "H" for key in ("market_pick", "gemini_pick", "codex_pick", "claude_pick", "grok_pick")})
        payload = {"rounds": [
            {"round": 1, "kuji": "toto", "matches": [match, {**match, "date": "2026-12-12"}]},
            {"round": 2, "kuji": "toto", "matches": [match]},
            {"round": 2, "kuji": "mini_a", "matches": [{**match, "away": "C"}]},
        ]}
        result = review.toto_review(payload, "2026-12-11")
        self.assertEqual(result["matches"], 1)
        self.assertEqual(result["rounds"], [1])
        self.assertEqual(result["hits"]["stat"], 1)

    def test_rank_agreement_scores_only_matched_races_and_preserves_full_denominator(self):
        day = "2026-12-11"
        a = {"stakes_codex": "1-2-3:100,1-3-2:100,2-1-3:100",
             "stakes_gemini": "3-2-1:100,2-1-3:100,1-2-3:100",
             "stakes_claude": "2-3-1:100,2-1-3:100,1-2-3:100"}
        b = dict(a, stakes_gemini="3-2-1:100,1-2-3:100,1-3-2:100")
        results = {key: {"date": day, "result": "2-1-3", "payout": 400} for key in ("A", "B")}
        report = review.rank_review({"A": a, "B": b}, results, day, day)
        pair = report["agreements"]["gemini+claude/2"]
        self.assertEqual(report["common_races"], 2)
        self.assertEqual(pair["matched"], 1)
        self.assertEqual(pair["on_matched"]["roi_pct"], 400)
        self.assertEqual(pair["on_all_with_codex_second"]["roi_pct"], 200)
