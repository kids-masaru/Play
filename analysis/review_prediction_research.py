"""Playの保存データを同一レース・同額で再採点する。出力は標準出力のみ。"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
from itertools import combinations
import json
import math
from pathlib import Path

from jev_pairing_performance import DEFAULT_HISTORY, DEFAULT_RESULTS, load_results
from jev_shadow import COMPATIBLE_EXPERIMENT_VERSIONS, STRATEGY_VERSION, load_history
from model_performance import DASHBOARD_MODELS
from analysis.boat_research_metrics import (
    PUBLIC, RANK_MODELS, agreed_pick, metrics, paired_delta, saved_choice_scores,
    saved_picks, summary_against, valid_combo,
)


ROOT = Path(__file__).resolve().parents[1]
MODEL_LABELS = {model["key"]: model["label"] for model in DASHBOARD_MODELS}
MIN_MARKET_ODDS = 100
JEV_CONTROLS = {
    "codex_jev": "codex_raw",
    "claude_jev": "claude_raw",
    "all_models_jev": None,  # 保存済み候補リストの先頭が支持数・提案額・オッズ順
    "value_fixed_jev": "value_raw_control",
}
def vote_top5(picks_by_model, ids):
    """全方式を同じ5点に固定し、票数同点なら各モデルの順位を使う。"""
    picks = {}
    for race_id in ids:
        points = Counter(combo for model in picks_by_model for combo in model[race_id])
        order = Counter()
        for model in picks_by_model:
            for rank, combo in enumerate(model[race_id]):
                order[combo] += 5 - rank
        picks[race_id] = tuple(sorted(points, key=lambda c: (-points[c], -order[c], c))[:5])
    return picks


def load_odds_maps(path, race_ids):
    # 締切前保存と日次採点に、価値スコアの実験コードは不要。
    from jev_value_score import load_odds_maps as load_exploration_odds

    return load_exploration_odds(path, race_ids)


def rank_review(predictions, results, start, end):
    """表示された順で1〜3番手を比べ、下位候補の一致も同額で採点する。"""
    pools = {model: {} for model in RANK_MODELS}
    for race_id, result in results.items():
        if not start <= result["date"] <= end:
            continue
        for model, field in RANK_MODELS.items():
            picks = saved_picks(predictions.get(race_id, {}), field)
            if len(picks) >= 3:
                pools[model][race_id] = picks[:3]

    def score_ranks(picks, ids):
        first = {race_id: (picks[race_id][0],) for race_id in ids}
        return {
            str(rank): summary_against(first, {rid: (picks[rid][rank - 1],) for rid in ids}, ids, results)
            for rank in (1, 2, 3)
        }

    common = sorted(set.intersection(*(set(pool) for pool in pools.values())))
    two_pick = {}
    for model, picks in pools.items():
        baseline = {race_id: picks[race_id][:2] for race_id in common}
        two_pick[model] = {
            f"{a}+{b}": summary_against(
                baseline, {race_id: (picks[race_id][a - 1], picks[race_id][b - 1]) for race_id in common},
                common, results,
            )
            for a, b in ((1, 2), (1, 3), (2, 3))
        }
    agreements = {}
    codex_second = {race_id: (pools["codex"][race_id][1],) for race_id in common}
    by_race = {race_id: {model: pool[race_id] for model, pool in pools.items()} for race_id in common}
    for names in (*combinations(RANK_MODELS, 2), tuple(RANK_MODELS)):
        for ranks in ((2,), (3,), (2, 3)):
            selected = {}
            for race_id in common:
                combo = agreed_pick(by_race[race_id], names, ranks)
                if combo:
                    selected[race_id] = (combo,)
            matched = [race_id for race_id in common if race_id in selected]
            fallback = {**codex_second, **selected}
            key = "+".join(names) + "/" + "-".join(map(str, ranks))
            agreements[key] = {
                "matched": len(matched),
                "on_matched": summary_against(codex_second, selected, matched, results),
                "codex_second_on_matched": metrics(codex_second, matched, results),
                "on_all_with_codex_second": summary_against(codex_second, fallback, common, results),
            }
    return {
        "start": start,
        "end": end,
        "common_races": len(common),
        "individual": {model: score_ranks(picks, sorted(picks)) for model, picks in pools.items()},
        "common": {model: score_ranks(picks, common) for model, picks in pools.items()},
        "two_pick_common": two_pick,
        "agreements": agreements,
    }


def model_review(predictions, results, start, end, odds_path):
    pools = {key: {} for key in MODEL_LABELS}
    targeted = 0
    for race_id, result in results.items():
        if not start <= result["date"] <= end:
            continue
        row = predictions.get(race_id, {})
        # 配信記録から見える対象。全モデルが欠測したレースの判別はできない。
        seen = False
        for key in pools:
            picks = saved_picks(row, key)
            seen |= bool(picks)
            if len(picks) >= 5:
                pools[key][race_id] = tuple(picks[:5])
        targeted += seen
    ids = sorted(set.intersection(*(set(pool) for pool in pools.values())))
    codex = pools["stakes_codex"]
    vs_codex = {}
    for key, pool in pools.items():
        common = sorted(codex.keys() & pool.keys())
        vs_codex[key] = {
            "codex": metrics(codex, common, results),
            "challenger": summary_against(codex, pool, common, results),
        }

    full_vote = vote_top5(list(pools.values()), ids)
    leave_one_out = {}
    for key in pools:
        challenger = vote_top5([pool for name, pool in pools.items() if name != key], ids)
        leave_one_out[key] = {
            **summary_against(full_vote, challenger, ids, results),
            "changed_races": sum(set(challenger[race_id]) != set(full_vote[race_id]) for race_id in ids),
        }
    stored_odds = load_odds_maps(odds_path, set(codex))
    market = {}
    for race_id, book in stored_odds.items():
        valid = {combo: odds for combo, odds in book.items() if valid_combo(combo)}
        if len(valid) >= MIN_MARKET_ODDS:
            market[race_id] = tuple(sorted(valid, key=lambda combo: (valid[combo], combo))[:5])
    market_ids = sorted(codex.keys() & market.keys())
    market_core_ids = sorted(set(market_ids) & set(ids))
    return {
        "start": start, "end": end, "observed_target_races": targeted,
        "complete_five_pick_counts": {key: len(picks) for key, picks in pools.items()},
        "common_races": len(ids),
        "models": {
            key: summary_against(codex, picks, ids, results)
            for key, picks in pools.items()
        },
        "vote_all": summary_against(codex, full_vote, ids, results),
        "vote_without_model": leave_one_out,
        "pairwise_vs_codex": vs_codex,
        "market_vs_codex": {
            "market": metrics(market, market_ids, results),
            "codex": summary_against(market, codex, market_ids, results),
            "all_six_common": metrics(market, market_core_ids, results),
        },
    }


def saved_choice_ranking(record):
    """保存分布から候補のみを順位付け。分布なし・同率首位を補完しない。"""
    order = saved_choice_scores(record)
    if len(order) < 2 or order[0][1] <= order[1][1]:
        return None
    # Jevの回答内での差。的中確率への読み替えはしない。
    return order[0][0], round(order[0][1] - order[1][1], 6)


def jev_cohorts(history, results):
    groups = defaultdict(list)
    exclusions = Counter()
    for (_, race_id, strategy, arm), record in history.items():
        if arm not in JEV_CONTROLS or strategy != STRATEGY_VERSION:
            continue
        if record.get("experiment_version") not in COMPATIBLE_EXPERIMENT_VERSIONS:
            continue
        result = results.get(race_id)
        if not result:
            continue
        if record.get("decision_source") != "jev":
            exclusions[arm, "no_api_answer"] += 1
            continue
        version = record.get("resolved_model") or "unknown"
        if version == record.get("requested_model"):
            # 既存履歴には「応答が版を返さなければ要求値で埋める」記録がある。
            version = f"requested-{version}" if version != "jev-latest" else "unknown"
        race_date = result["date"]
        cutoff = record.get("historical_cutoff")
        created = str(record.get("created_at") or "")[:10]
        if not cutoff or cutoff >= race_date or record.get("date") != race_date or not created or created > race_date:
            exclusions[arm, "date_guard"] += 1
            continue
        baseline_arm = JEV_CONTROLS[arm]
        candidates = record.get("candidate_snapshot") or []
        snapshots = {item.get("combo") for item in candidates}
        if baseline_arm:
            base = history.get((race_date, race_id, strategy, baseline_arm), {})
            baseline = base.get("selected_candidate")
            raw_picks = base.get("raw_picks") or base.get("candidate_snapshot") or []
            if {item.get("combo") for item in raw_picks} != snapshots:
                exclusions[arm, "different_candidate_set"] += 1
                continue
        else:
            baseline = candidates[0].get("combo") if candidates else None
        ranking = saved_choice_ranking(record)
        if baseline not in snapshots or not ranking:
            exclusions[arm, "missing_choice_or_tie"] += 1
            continue
        chosen, margin = ranking
        original = record.get("selected_candidate")
        groups[arm, version, record.get("question_version") or "unknown"].append(
            (race_id, baseline, chosen, margin, original if original in snapshots else None)
        )
    return groups, exclusions


def jev_review(history, results):
    groups, exclusions = jev_cohorts(history, results)
    output = {}
    for group, rows in sorted(groups.items()):
        ids = sorted(row[0] for row in rows)
        base = {race_id: (baseline,) for race_id, baseline, _, _, _ in rows}
        challenger = {race_id: (chosen,) for race_id, _, chosen, _, _ in rows}
        original = {race_id: (pick,) for race_id, _, _, _, pick in rows if pick}
        accepted_ids = [race_id for race_id in ids if race_id in original]
        abstained_ids = [race_id for race_id in ids if race_id not in original]
        runner_up = {}
        third = {}
        raw_second = {}
        for race_id in ids:
            race_date = results[race_id]["date"]
            saved = history[(race_date, race_id, STRATEGY_VERSION, group[0])]
            ranked = saved_choice_scores(saved)
            if len(ranked) >= 2 and (len(ranked) == 2 or ranked[1][1] > ranked[2][1]):
                runner_up[race_id] = (ranked[1][0],)
                raw = history.get((race_date, race_id, STRATEGY_VERSION, JEV_CONTROLS[group[0]]), {})
                raw_picks = raw.get("raw_picks") or []
                if len(raw_picks) >= 2 and valid_combo(raw_picks[1].get("combo")):
                    raw_second[race_id] = (raw_picks[1]["combo"],)
                if len(ranked) >= 3 and (len(ranked) == 3 or ranked[2][1] > ranked[3][1]):
                    third[race_id] = (ranked[2][0],)
        runner_up_comparisons = {}
        for label, cohort in (("all", ids), ("abstained", abstained_ids)):
            common = [race_id for race_id in cohort if race_id in runner_up]
            comparison = {
                "baseline": metrics(base, common, results),
                "jev_top1": metrics(challenger, common, results),
                "jev_top2_only": summary_against(base, runner_up, common, results),
            }
            if raw_second:
                second_common = [race_id for race_id in common if race_id in raw_second]
                comparison["compared_with_raw_second"] = {
                    "raw_second": metrics(raw_second, second_common, results),
                    "jev_second": summary_against(raw_second, runner_up, second_common, results),
                }
            third_common = [race_id for race_id in common if race_id in third]
            if third_common:
                comparison["third_rank_same_races"] = {
                    "raw_first": metrics(base, third_common, results),
                    "jev_first": metrics(challenger, third_common, results),
                    "jev_second": metrics(runner_up, third_common, results),
                    "jev_third": summary_against(runner_up, third, third_common, results),
                }
            runner_up_comparisons[label] = comparison
        by_day = defaultdict(list)
        for row in rows:
            by_day[results[row[0]]["date"]].append(row)
        coverage = {}
        for fraction in (10, 20, 30):
            selected = set()
            for day_rows in by_day.values():
                ordered = sorted(day_rows, key=lambda row: (-row[3], row[0]))
                # 小標本でも対象を残すため、1日ごとに切り上げ。実際の割合は件数で示す。
                selected.update(row[0] for row in ordered[:math.ceil(len(ordered) * fraction / 100)])
            gated_base = {race_id: base[race_id] for race_id in selected}
            gated_jev = {race_id: challenger[race_id] for race_id in selected}
            coverage[str(fraction)] = {
                "selected": len(selected),
                "baseline_roi": metrics(gated_base, ids, results)["roi_pct"],
                "jev_roi": metrics(gated_jev, ids, results)["roi_pct"],
                **paired_delta(gated_base, gated_jev, ids, results),
            }
        output["/".join(group)] = {
            "start": results[ids[0]]["date"],
            "end": results[ids[-1]]["date"],
            "baseline": metrics(base, ids, results),
            "jev_top1": metrics(challenger, ids, results),
            "original_selected": metrics(original, ids, results),
            "baseline_where_jev_selected": metrics(base, accepted_ids, results),
            "baseline_where_jev_abstained": metrics(base, abstained_ids, results),
            "jev_top1_where_jev_abstained": summary_against(base, challenger, abstained_ids, results),
            "runner_up_exploratory": runner_up_comparisons,
            "disagreed": sum(base[race_id] != challenger[race_id] for race_id in ids),
            **paired_delta(base, challenger, ids, results),
            "daily_margin_coverage": coverage,
        }
    return {"groups": output, "excluded": {"/".join(key): value for key, value in sorted(exclusions.items())}}


def toto_review(payload, end):
    fields = ("market_pick", "gemini_pick", "codex_pick", "claude_pick", "grok_pick")
    scores = Counter()
    ids = set()
    rounds = set()
    for view in sorted(payload["rounds"], key=lambda row: row["round"]):
        if view["kuji"] != "toto":
            continue
        for match in view["matches"]:
            game = (match["date"], match["home"], match["away"])
            choices = {"stat": (match.get("stats") or {}).get("pick"), **{key: match.get(key) for key in fields}}
            actual = match.get("result")
            if (not match.get("date") or match["date"] > end or game in ids or actual not in {"H", "D", "A"}
                    or any(pick not in {"H", "D", "A"} for pick in choices.values())):
                continue
            ids.add(game)
            rounds.add(view["round"])
            scores.update({key: int(pick == actual) for key, pick in choices.items()})
    return {"matches": len(ids), "rounds": sorted(rounds), "hits": dict(scores)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=lambda value: date.fromisoformat(value).isoformat(), help="ボートの評価初日（既定はモデル30日、Jev全期間）")
    parser.add_argument("--end", type=lambda value: date.fromisoformat(value).isoformat(), help="評価に含める最終日")
    parser.add_argument("--rank-only", action="store_true", help="順位と候補の一致だけを採点する")
    args = parser.parse_args()
    results = {
        k: r for k, r in load_results(DEFAULT_RESULTS).items()
        if valid_combo(r["result"]) and math.isfinite(r["payout"]) and r["payout"] > 0
        and (not args.end or r["date"] <= args.end)
    }
    if not results:
        parser.error("指定した期間に採点できる確定結果がありません。")
    end = date.fromisoformat(max(row["date"] for row in results.values()))
    start = args.start or (end - timedelta(days=29)).isoformat()
    if start > end.isoformat():
        parser.error("指定した期間に採点できる確定結果がありません。")
    predictions = json.loads((PUBLIC / "ai_predictions_summary.json").read_text(encoding="utf-8"))
    ranks = rank_review(predictions, results, start, end.isoformat())
    if args.rank_only:
        print(json.dumps(ranks, ensure_ascii=False, indent=2))
        return
    toto = json.loads((PUBLIC / "toto_rounds.json").read_text(encoding="utf-8"))
    jev_results = {key: row for key, row in results.items() if not args.start or row["date"] >= args.start}
    print(json.dumps({
        "evaluation_end": end.isoformat(),
        "models": model_review(predictions, results, start, end.isoformat(), PUBLIC / "daily_odds_3t.csv"),
        "ranks": ranks,
        "jev": jev_review(load_history(DEFAULT_HISTORY), jev_results),
        "toto_current_display": toto_review(toto, end.isoformat()),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
