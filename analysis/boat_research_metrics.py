"""買い目とモデルの比較に共通する採点処理。"""

from collections import Counter, defaultdict
import math
from pathlib import Path
import random
import re

from model_performance import parse_stakes
from paired_stats import robustness_metrics


PUBLIC = Path(__file__).resolve().parents[1] / "dashboard" / "public" / "daily_data"
VALID_COMBO = re.compile(r"[1-6]-[1-6]-[1-6]")
RANK_MODELS = {
    "codex": "stakes_codex",
    "gemini": "stakes_gemini",
    "claude": "stakes_claude",
}


def valid_combo(value):
    return isinstance(value, str) and bool(VALID_COMBO.fullmatch(value)) and len(set(value.split("-"))) == 3


def cashflow(picks, result):
    refunds = set(result.get("refund_lanes", ()))
    return {
        "invest": 100 * sum(not refunds.intersection(pick.split("-")) for pick in picks),
        "return": result["payout"] if result["result"] in picks else 0,
    }


def metrics(picks, ids, results):
    graded = robustness_metrics([cashflow(picks.get(race_id, ()), results[race_id]) for race_id in ids])
    keys = (
        "graded_races", "purchased_races", "hits", "hit_rate_pct", "profit_yen",
        "roi_pct", "roi_without_top3_wins_pct", "max_drawdown_yen",
    )
    return {key: graded[key] for key in keys}


def paired_delta(base, challenger, ids, results):
    """同日内の相関を残すため、レースではなく開催日ごとに再抽出。"""
    by_day = defaultdict(list)
    for race_id in ids:
        result = results[race_id]
        a = cashflow(base.get(race_id, ()), result)
        b = cashflow(challenger.get(race_id, ()), result)
        by_day[result["date"]].append((b["return"] - b["invest"]) - (a["return"] - a["invest"]))
    blocks = [(sum(rows), len(rows)) for rows in by_day.values()]
    count = len(blocks)
    interval = None
    if count >= 10:
        rng = random.Random(20261212)
        estimates = []
        for _ in range(2000):
            sample = rng.choices(blocks, k=count)
            estimates.append(sum(total for total, _ in sample) / sum(n for _, n in sample))
        estimates.sort()
        interval = [round(estimates[50], 1), round(estimates[1949], 1)]
    return {
        "days": count,
        "delta_yen_per_race": round(sum(total for total, _ in blocks) / len(ids), 1) if ids else None,
        "ci95": interval,
    }


def summary_against(baseline, picks, ids, results):
    return {**metrics(picks, ids, results), **paired_delta(baseline, picks, ids, results)}


def saved_picks(row, field):
    return tuple(dict.fromkeys(p["combo"] for p in parse_stakes(row.get(field)) if valid_combo(p["combo"])))


def agreed_pick(picks_by_model, names, ranks):
    """別々のモデルの支持を数え、最多票が単独の場合にだけ1点を選ぶ。"""
    support = Counter(picks_by_model[model][rank - 1] for model in names for rank in ranks)
    most = support.most_common(2)
    if most[0][1] >= 2 and (len(most) == 1 or most[0][1] > most[1][1]):
        return most[0][0]
    return None


def saved_choice_scores(record):
    """見送り回答を除いた、比較可能な候補の保存スコアを返す。"""
    candidates = {item.get("combo"): item for item in record.get("candidate_snapshot", []) if valid_combo(item.get("combo"))}
    probs = ((record.get("answers") or {}).get("candidate") or {}).get("probabilities")
    if not isinstance(probs, dict):
        return []
    scores = {combo: probs.get("candidate_" + combo.replace("-", "_")) for combo in candidates}
    if not scores or any(type(p) not in (int, float) or not math.isfinite(p) or not 0 <= p <= 1 for p in scores.values()):
        return []
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))
