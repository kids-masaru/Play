"""当地成績と直近45日のモーター成績で、Codexの2点のうち最大1点を差し替える。"""

from collections import Counter, defaultdict
import csv
from datetime import date
import math

from analysis.boat_research_metrics import RANK_MODELS, metrics, valid_combo


START = "2026-12-18"
VERSION = "boat_venue_motor_v1"
LANES = "123456"
MOTOR_DAYS = 45
SHRINKAGE = 20
FINISH_WEIGHTS = (2, 1, 0.5)
LOCAL_WEIGHT = 12
MOTOR_WEIGHT = 6
STRESS_COUNT = 3


def context_for_day(card_path, day, target_ids, results):
    """当日の出走表と前日までの確定結果をつなぎ、試算と同じ補正を計算する。"""
    cards = defaultdict(dict)
    by_date = defaultdict(list)
    with card_path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not {"ID", "Date", "Lane", "PlayerID", "Motor"}.issubset(reader.fieldnames or ()):
            raise ValueError("出走表の列が揃っていません。")
        for row in reader:
            key, row_day = row["ID"], row["Date"]
            if not key or not row_day:
                continue
            if row_day == day:
                if key not in target_ids:
                    continue
            elif row_day > day or row_day != results.get(key, {}).get("date"):
                continue
            lane, player = row["Lane"] or "", (row["PlayerID"] or "").strip()
            if len(lane) == 1 and lane in LANES and player.isdecimal() and int(player) > 0:
                cards[key][lane] = (player, (row["Motor"] or "").strip())
    for key, card in cards.items():
        if len(card) != 6 or len({player for player, _ in card.values()}) != 6:
            continue
        result = results.get(key, {})
        if key in target_ids:
            by_date[day].append(key)
        elif (valid_combo(result.get("result")) and math.isfinite(result["payout"])
              and result["payout"] > 0):
            by_date[result["date"]].append(key)
    if not by_date[day]:
        return {}

    lane_n, lane_top3 = Counter(), Counter()
    racer_n, racer_resid = Counter(), Counter()
    local_n, local_resid = Counter(), Counter()
    motor_history = defaultdict(list)
    motor_start = date.fromisoformat(day).toordinal() - MOTOR_DAYS
    for history_day, keys in sorted(by_date.items()):
        if history_day >= day:
            break
        day_index = date.fromisoformat(history_day).toordinal()
        # 各日の艇番の有利不利は、その前日までで固定する。
        lane_rates = {lane: (lane_top3[lane] + 5) / (lane_n[lane] + 10) for lane in LANES}
        for key in keys:
            venue, top3 = key.split("_")[1], results[key]["result"].split("-")
            for lane, (player, motor) in cards[key].items():
                placed = lane in top3
                residual = placed - lane_rates[lane]
                local_key = (player, venue)
                lane_n[lane] += 1
                lane_top3[lane] += placed
                racer_n[player] += 1
                racer_resid[player] += residual
                local_n[local_key] += 1
                local_resid[local_key] += residual
                if day_index >= motor_start and motor.isdecimal() and int(motor) > 0:
                    racer_average = racer_resid[player] / (racer_n[player] + SHRINKAGE)
                    motor_history[venue, motor].append(residual - racer_average)

    output = {}
    for key in by_date[day]:
        venue = key.split("_")[1]
        output[key] = {}
        for lane, (player, motor) in cards[key].items():
            local_key = (player, venue)
            racer_average = racer_resid[player] / (racer_n[player] + SHRINKAGE)
            local = (local_resid[local_key] - racer_average * local_n[local_key]) / (local_n[local_key] + SHRINKAGE)
            motor_rows = motor_history.get((venue, motor), ())
            output[key][lane] = (local, sum(motor_rows) / (len(motor_rows) + SHRINKAGE))
    return output


def select(picks, boats):
    """探索で選んだ票数、係数、同点順を版内で固定する。"""
    base = tuple(picks["codex"][1:3])
    models = [picks[model][:3] for model in RANK_MODELS]
    ranks = Counter(combo for order in models for combo in order[1:3])
    seconds = Counter(order[1] for order in models)
    all_support = Counter(combo for order in models for combo in order)
    own = {combo: index for index, combo in enumerate(picks["codex"][:3])}
    pool = (*base, *(combo for combo, votes in ranks.items() if votes >= 2 and combo not in base))

    def score(combo):
        weighted = tuple(zip(combo.split("-"), FINISH_WEIGHTS, strict=True))
        local = sum(boats[lane][0] * weight for lane, weight in weighted)
        motor = sum(boats[lane][1] * weight for lane, weight in weighted)
        return (ranks[combo] + LOCAL_WEIGHT * local + MOTOR_WEIGHT * motor,
                seconds[combo], all_support[combo], -own.get(combo, 4), combo)

    best = max(pool, key=score)
    return base, tuple(dict.fromkeys((best, *base)))[:2]


def eligible_models(picks):
    return all(len(picks.get(model, ())) >= 3 for model in RANK_MODELS)


def saved_pair(entry):
    pair = entry.get("venue_motor", {})
    if pair.get("version") != VERSION:
        return None
    base, chosen = pair.get("baseline", ()), pair.get("challenger", ())
    if any(len(arm) != 2 or not all(valid_combo(pick) for pick in arm) or len(set(arm)) != 2
           for arm in (base, chosen)) or not set(base).intersection(chosen):
        return None
    return base, chosen


def report(targets, settled, results):
    pairs = {key: pair for key, entry in targets.items()
             if entry["date"] >= START and entry["status"] == "captured" and (pair := saved_pair(entry))}
    ids = [key for key in settled if key in pairs]
    baseline = {key: pairs[key][0] for key in ids}
    challenger = {key: pairs[key][1] for key in ids}
    outcomes = {}
    hit_changes = []
    for key in ids:
        result = results[key]
        winning = result["result"]
        base_hit, trial_hit = outcomes[key] = (winning in baseline[key], winning in challenger[key])
        if base_hit != trial_hit:
            hit_changes.append({"race_id": key, "result": winning, "payout": result["payout"],
                                "outcome": "gained" if trial_hit else "lost"})
    # 上位配当はどちらかが的中したレースから選び、投資・払戻を両方式から同じように外す。
    big_wins = sorted((key for key in ids if any(outcomes[key])), key=lambda key: -results[key]["payout"])
    removed = set(big_wins[:STRESS_COUNT])
    stress_ids = [key for key in ids if key not in removed]
    return {
        "start": START, "version": VERSION, "saved": len(pairs), "settled": len(ids),
        "missing_inputs": sum(entry["date"] >= START and entry["status"] == "captured" and key not in pairs
                              for key, entry in targets.items()),
        "changed": sum(set(baseline[key]) != set(challenger[key]) for key in ids),
        "gained_hits": sum(outcome == (False, True) for outcome in outcomes.values()),
        "lost_hits": sum(outcome == (True, False) for outcome in outcomes.values()),
        "hit_changes": hit_changes[::-1],
        "baseline": metrics(baseline, ids, results),
        "challenger": metrics(challenger, ids, results),
        "excluded_races": len(removed),
        "baseline_stress_roi_pct": metrics(baseline, stress_ids, results)["roi_pct"],
        "challenger_stress_roi_pct": metrics(challenger, stress_ids, results)["roi_pct"],
    }
