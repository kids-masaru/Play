"""Jev価値スコア実験用の、説明可能な確率校正と期待値計算。

予測時点のオッズとモデル一致度だけを使い、過去の確定結果で市場確率を
控えめに補正する。Jevのconfidenceは確率として利用しない。
"""

from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


SCORE_VERSION = "jev_value_score_v1"
PRIOR_STRENGTH = 50.0
LOWER_BOUND_Z = 1.0
MIN_COMPLETE_ODDS = 100
MIN_EXACT_BUCKET = 20
MIN_SUPPORT_BUCKET = 50
MIN_GLOBAL_BUCKET = 100
STANDARD_STAKE_YEN = 100


def _safe_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _normalize_combo(value: Any) -> str:
    digits = [char for char in str(value or "") if char.isdigit()]
    if len(digits) < 3 or len(set(digits[:3])) != 3:
        return ""
    return "-".join(digits[:3])


def _logit(probability: float) -> float:
    clipped = min(1.0 - 1e-6, max(1e-6, probability))
    return math.log(clipped / (1.0 - clipped))


def _logistic(value: float) -> float:
    if value >= 0:
        exp_value = math.exp(-value)
        return 1.0 / (1.0 + exp_value)
    exp_value = math.exp(value)
    return exp_value / (1.0 + exp_value)


def _odds_band(odds: float) -> str:
    if odds <= 10:
        return "le10"
    if odds <= 20:
        return "le20"
    if odds <= 50:
        return "le50"
    return "gt50"


def _support_band(ratio: float) -> str:
    if ratio <= 0.25:
        return "le25"
    if ratio <= 0.50:
        return "le50"
    if ratio <= 0.75:
        return "le75"
    return "gt75"


@dataclass
class BucketStats:
    rows: int = 0
    hits: int = 0
    market_probability_sum: float = 0.0

    def add(self, market_probability: float, hit: bool) -> None:
        self.rows += 1
        self.hits += int(hit)
        self.market_probability_sum += market_probability

    @property
    def average_market_probability(self) -> float:
        if not self.rows:
            return 0.0
        return self.market_probability_sum / self.rows


@dataclass
class CalibrationProfile:
    exact: dict[tuple[str, str], BucketStats]
    support: dict[str, BucketStats]
    global_stats: BucketStats
    latest_result_date: str
    source_races: int

    @classmethod
    def empty(cls) -> "CalibrationProfile":
        return cls({}, {}, BucketStats(), "", 0)

    def choose_bucket(self, odds: float, support_ratio: float) -> tuple[str, BucketStats] | None:
        exact_key = (_odds_band(odds), _support_band(support_ratio))
        exact = self.exact.get(exact_key)
        if exact and exact.rows >= MIN_EXACT_BUCKET:
            return f"exact:{exact_key[0]}:{exact_key[1]}", exact
        support_key = _support_band(support_ratio)
        support = self.support.get(support_key)
        if support and support.rows >= MIN_SUPPORT_BUCKET:
            return f"support:{support_key}", support
        if self.global_stats.rows >= MIN_GLOBAL_BUCKET:
            return "global", self.global_stats
        return None


def load_results(path: Path, target_date: str) -> dict[str, dict[str, str]]:
    """対象日より前に確定した結果だけを読み込む。"""

    results: dict[str, dict[str, str]] = {}
    if not path.exists():
        return results
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            race_id = str(row.get("ID") or row.get("RaceID") or "").strip()
            date = str(row.get("Date") or "").strip()
            result = _normalize_combo(row.get("Result"))
            if race_id and result and date and date < target_date:
                results[race_id] = {"date": date, "result": result}
    return results


def calibration_records(
    history_records: Iterable[dict[str, Any]],
    results: dict[str, dict[str, str]],
) -> dict[str, dict[str, Any]]:
    """全モデルJevの事前候補をレースごとに1件へ正規化する。"""

    selected: dict[str, dict[str, Any]] = {}
    for record in history_records:
        if record.get("experiment_id") != "all_models_jev":
            continue
        race_id = str(record.get("race_id") or "")
        if race_id not in results or not isinstance(record.get("candidate_snapshot"), list):
            continue
        previous = selected.get(race_id)
        if previous is None or str(record.get("created_at") or "") > str(previous.get("created_at") or ""):
            selected[race_id] = record
    return selected


def load_odds_maps(path: Path, race_ids: set[str]) -> dict[str, dict[str, float]]:
    """必要なレースだけをCSVから読み、最初の予測時点オッズを保持する。"""

    odds_by_race: dict[str, dict[str, float]] = defaultdict(dict)
    if not race_ids or not path.exists():
        return {}
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            race_id = str(row.get("ID") or "").strip()
            if race_id not in race_ids:
                continue
            combo = _normalize_combo(row.get("Combination"))
            odds = _safe_float(row.get("Odds"))
            if combo and odds and odds > 1 and combo not in odds_by_race[race_id]:
                odds_by_race[race_id][combo] = odds
    return dict(odds_by_race)


def normalized_market_probabilities(odds_map: dict[str, float]) -> dict[str, float]:
    """全120通りの逆オッズを正規化し、控除込み市場確率を作る。"""

    if len(odds_map) < MIN_COMPLETE_ODDS:
        return {}
    inverse = {combo: 1.0 / odds for combo, odds in odds_map.items() if odds > 1}
    total = sum(inverse.values())
    if total <= 0:
        return {}
    return {combo: value / total for combo, value in inverse.items()}


def build_profile(
    records: dict[str, dict[str, Any]],
    results: dict[str, dict[str, str]],
    odds_by_race: dict[str, dict[str, float]],
) -> CalibrationProfile:
    """一致度×オッズ帯の実績を、未来情報なしで集計する。"""

    exact: dict[tuple[str, str], BucketStats] = defaultdict(BucketStats)
    support: dict[str, BucketStats] = defaultdict(BucketStats)
    global_stats = BucketStats()
    used_races = 0
    latest_date = ""
    for race_id, record in records.items():
        result = results.get(race_id)
        market = normalized_market_probabilities(odds_by_race.get(race_id, {}))
        if not result or not market:
            continue
        active_models = int((record.get("agreement") or {}).get("active_model_count") or 0)
        if active_models <= 0:
            continue
        race_used = False
        for candidate in record.get("candidate_snapshot", []):
            if not isinstance(candidate, dict):
                continue
            combo = _normalize_combo(candidate.get("combo"))
            probability = market.get(combo)
            odds = odds_by_race.get(race_id, {}).get(combo)
            if not combo or probability is None or odds is None:
                continue
            support_ratio = min(1.0, float(candidate.get("model_count") or 0) / active_models)
            hit = combo == result["result"]
            exact[(_odds_band(odds), _support_band(support_ratio))].add(probability, hit)
            support[_support_band(support_ratio)].add(probability, hit)
            global_stats.add(probability, hit)
            race_used = True
        if race_used:
            used_races += 1
            latest_date = max(latest_date, result["date"])
    return CalibrationProfile(dict(exact), dict(support), global_stats, latest_date, used_races)


def score_candidate(
    *,
    combo: str,
    odds: float,
    market_probability: float,
    support_ratio: float,
    profile: CalibrationProfile,
) -> dict[str, Any]:
    """市場確率へ一致度別の過去補正を加え、保守的期待値を返す。"""

    chosen = profile.choose_bucket(odds, support_ratio)
    if chosen is None:
        bucket_name = "market_only"
        calibrated = market_probability
        effective_rows = PRIOR_STRENGTH
        bucket_rows = 0
    else:
        bucket_name, bucket = chosen
        average_market = max(1e-6, bucket.average_market_probability)
        posterior_rate = (
            bucket.hits + PRIOR_STRENGTH * average_market
        ) / (bucket.rows + PRIOR_STRENGTH)
        correction = _logit(posterior_rate) - _logit(average_market)
        calibrated = _logistic(_logit(market_probability) + correction)
        effective_rows = bucket.rows + PRIOR_STRENGTH
        bucket_rows = bucket.rows

    standard_error = math.sqrt(max(0.0, calibrated * (1.0 - calibrated) / effective_rows))
    lower_probability = max(0.0, calibrated - LOWER_BOUND_Z * standard_error)
    return {
        "combo": combo,
        "odds": round(odds, 4),
        "market_probability": round(market_probability, 8),
        "calibrated_probability": round(calibrated, 8),
        "lower_probability": round(lower_probability, 8),
        "expected_value": round(calibrated * odds - 1.0, 6),
        "conservative_expected_value": round(lower_probability * odds - 1.0, 6),
        "support_ratio": round(support_ratio, 4),
        "calibration_bucket": bucket_name,
        "calibration_rows": bucket_rows,
        "score_version": SCORE_VERSION,
    }


def score_state(
    state: dict[str, Any],
    odds_map: dict[str, float],
    profile: CalibrationProfile,
) -> dict[str, Any]:
    """Jev stateの候補へ価値スコアを付ける。入力stateは変更しない。"""

    cloned = json.loads(json.dumps(state, ensure_ascii=False))
    market = normalized_market_probabilities(odds_map)
    active_models = int((cloned.get("agreement") or {}).get("active_model_count") or 0)
    scored = []
    for candidate in cloned.get("candidates", []):
        combo = _normalize_combo(candidate.get("combo"))
        odds = odds_map.get(combo)
        probability = market.get(combo)
        if not combo or odds is None or probability is None or active_models <= 0:
            continue
        support_ratio = min(1.0, float(candidate.get("model_count") or 0) / active_models)
        score = score_candidate(
            combo=combo,
            odds=odds,
            market_probability=probability,
            support_ratio=support_ratio,
            profile=profile,
        )
        scored.append(
            {
                **candidate,
                **score,
                "original_proposed_stake_yen": int(candidate.get("total_proposed_stake_yen") or 0),
                "total_proposed_stake_yen": STANDARD_STAKE_YEN,
            }
        )
    scored.sort(
        key=lambda item: (
            -float(item["conservative_expected_value"]),
            -int(item.get("model_count") or 0),
            str(item["combo"]),
        )
    )
    cloned["candidates"] = scored
    cloned["value_score"] = {
        "version": SCORE_VERSION,
        "calibration_cutoff": profile.latest_result_date,
        "calibration_races": profile.source_races,
        "calibration_candidate_rows": profile.global_stats.rows,
        "complete_odds_count": len(odds_map),
        "standard_stake_yen": STANDARD_STAKE_YEN,
    }
    cloned.setdefault("data_quality", {})["complete_odds_count"] = len(odds_map)
    return cloned

