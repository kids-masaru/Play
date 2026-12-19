"""朝の順位とJevを締切前に保存し、日次の確定結果で採点する。"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from itertools import combinations
import json
import math
import re

import requests
from bs4 import BeautifulSoup

from analysis import boat_venue_motor
from analysis.boat_model_trial import OUTPUT as TRIAL_OUTPUT, run as run_model_trial, trial_report
from analysis.boat_research_metrics import (
    PUBLIC, RANK_MODELS, agreed_pick, cashflow, metrics, saved_choice_scores, saved_picks,
    summary_against, valid_combo,
)
from jev_pairing_performance import DEFAULT_RESULTS, load_results, write_output
from jev_shadow import DEFAULT_HISTORY, JST, QUESTION_VERSION, SELECTOR_QUESTION_VERSION, STRATEGY_VERSION, load_history
from paired_stats import DECISION_SAMPLE
from utils.boat_venues import VENUE_MAP


OUTPUT = PUBLIC.parents[2] / "tmp" / "boat-rank-research"
RACE_CARDS = PUBLIC.parents[2] / "daily_data" / "daily_raw_race_data.csv"
PAST_RESULTS = PUBLIC.parents[2] / "past_data" / "past_history_results.csv"
ASTRA_REQUEST = TRIAL_OUTPUT / "astra-initial-request.json"
ASTRA_ATTEMPT = TRIAL_OUTPUT / "astra-initial-attempt.json"
START = "2026-12-13"
VERSION = "boat_rank_forward_v1"
JEV_VERSION = "jev-1.14.0"
# v3の変更は別アームの追加。順位比較に使う既存3アームはv2と共通。
JEV_PAIRING_VERSIONS = {"jev_pairing_v2", "jev_pairing_v3"}
JEV_ARMS = ("codex", "claude", "all_models")
VENUE_CODES = {name: code for code, name in VENUE_MAP.items()}
RACE_LIST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
}
PRIMARY = ("codex/1", "codex/2", "jev/codex/2", "agree/gemini+claude/2")


def official_schedule(html, day):
    """公式出走表の12列を位置のまま読む。中止や空欄は欠測とする。"""
    soup = BeautifulSoup(html, "html.parser")
    for row in soup.find_all("tr"):
        cells = [cell.get_text(strip=True) for cell in row.find_all(["td", "th"], recursive=False)]
        if len(cells) == 13 and cells[0] == "締切予定時刻":
            return {
                number: datetime.combine(day, time.fromisoformat(value), JST)
                for number, value in enumerate(cells[1:], 1)
                if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)
            }
    raise ValueError("公式の締切予定時刻を確認できません。")


def fetch_schedule(venue, day):
    url = f"https://www.boatrace.jp/owpc/pc/race/racelist?rno=1&jcd={VENUE_CODES[venue]}&hd={day:%Y%m%d}"
    try:
        response = requests.get(url, headers=RACE_LIST_HEADERS, timeout=(5, 20))
        response.raise_for_status()
        return url, official_schedule(response.content.decode("utf-8"), day)
    except (requests.RequestException, ValueError):
        return url, {}


def observed_before(record, day, cutoff):
    try:
        stamp = datetime.fromisoformat(record["created_at"])
        return stamp.tzinfo is not None and stamp.astimezone(JST).date().isoformat() == day and stamp <= cutoff
    except (KeyError, TypeError, ValueError):
        return False


def jev_ranks(history, race_id, day, captured_at, models):
    """発走前の確かな応答版のみ採用し、順位境界の同率は欠測として残す。"""
    ranks = {}
    for model in JEV_ARMS:
        decision = history.get((day, race_id, STRATEGY_VERSION, f"{model}_jev"), {})
        question = QUESTION_VERSION if model == "all_models" else SELECTOR_QUESTION_VERSION
        if (decision.get("decision_source") != "jev"
                or decision.get("experiment_version") not in JEV_PAIRING_VERSIONS
                or decision.get("question_version") != question
                or decision.get("resolved_model") != JEV_VERSION
                or decision.get("resolved_model") == decision.get("requested_model")
                or not "" < (decision.get("historical_cutoff") or "") < day
                or not observed_before(decision, day, captured_at)):
            continue
        scores = saved_choice_scores(decision)
        if not scores:
            continue
        if model != "all_models":
            raw = history.get((day, race_id, STRATEGY_VERSION, f"{model}_raw"), {})
            raw_order = tuple(pick.get("combo") for pick in raw.get("raw_picks", ()))
            if (not observed_before(raw, day, captured_at) or raw_order != models[model]
                    or set(raw_order) != {combo for combo, _ in scores}):
                continue
        unique = {score for score, count in Counter(score for _, score in scores).items() if count == 1}
        ranks[model] = {
            "observed_at": decision["created_at"], "input_sha256": decision.get("input_sha256"),
            "picks": [combo if score in unique else None for combo, score in scores[:3]],
        }
    return ranks


def capture_venue_motor(targets, day, results):
    if day < boat_venue_motor.START:
        return False
    now = datetime.now(JST)
    eligible = {key: entry for key, entry in targets.items()
                if entry["status"] == "captured" and "venue_motor" not in entry and key not in results
                and now < datetime.fromisoformat(entry["deadline"]) and boat_venue_motor.eligible_models(entry["picks"])}
    if not eligible:
        return False
    try:
        history = {**load_results(PAST_RESULTS), **results}
        contexts = boat_venue_motor.context_for_day(RACE_CARDS, day, eligible, history)
    except (OSError, ValueError, KeyError) as error:
        print(f"当地・モーターの比較データを読み込めませんでした: {type(error).__name__}")
        return False
    saved = False
    for key, boats in contexts.items():
        entry = eligible[key]
        picks = {model: entry["picks"][model][:3] for model in RANK_MODELS}
        baseline, challenger = boat_venue_motor.select(picks, boats)
        captured_at = datetime.now(JST)
        if captured_at >= datetime.fromisoformat(entry["deadline"]):
            continue
        entry["venue_motor"] = {
            "version": boat_venue_motor.VERSION, "captured_at": captured_at.isoformat(),
            "baseline": baseline, "challenger": challenger,
        }
        saved = True
    return saved


def capture(path, race_info, results):
    day = datetime.now(JST).date()
    date_text = day.isoformat()
    if date_text < START or race_info.get("date") != date_text:
        return
    generated = datetime.fromisoformat(race_info["generated_at"])
    generated = generated.astimezone(JST) if generated.tzinfo else generated.replace(tzinfo=JST)
    if generated.date() != day or generated > datetime.now(JST):
        raise ValueError("対象日の予測作成時刻を確認できません。")
    snapshot = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if snapshot and (snapshot.get("version") != VERSION or snapshot.get("date") != date_text):
        raise ValueError("保存済みの比較版が異なります。")
    snapshot.update(version=VERSION, date=date_text)
    targets = snapshot.setdefault("targets", {})
    incoming = {
        race["race_id"]: race for race in race_info["races"]
        if race.get("date") == date_text and targets.get(race["race_id"], {}).get("status") != "captured"
    }
    if not incoming:
        if capture_venue_motor(targets, date_text, results):
            write_output(path, snapshot)
        return
    venues = sorted({race["venue"] for race in incoming.values() if race["venue"] in VENUE_CODES
                     and race["race_id"] not in results})
    with ThreadPoolExecutor(max_workers=4) as pool:
        schedules = dict(zip(venues, pool.map(lambda name: fetch_schedule(name, day), venues), strict=True))
    history = load_history(DEFAULT_HISTORY)
    for race_id, race in incoming.items():
        captured_at = datetime.now(JST)
        source, schedule = schedules.get(race["venue"], (None, {}))
        deadline = schedule.get(race["r"])
        status = "captured"
        if race_id in results:
            status = "already_settled"
        elif deadline is None:
            status = "unknown_deadline"
        elif captured_at >= deadline:
            status = "after_deadline"
        entry = {
            "status": status, "schedule_url": source, "captured_at": captured_at.isoformat(),
            "deadline": deadline.isoformat() if deadline else None,
        }
        if status == "captured":
            models = {model: saved_picks(race, f"ai_picks_{model}") for model in RANK_MODELS}
            entry.update(
                generated_at=generated.isoformat(), picks=models,
                jev=jev_ranks(history, race_id, date_text, captured_at, models),
            )
        targets[race_id] = entry
    capture_venue_motor(targets, date_text, results)
    write_output(path, snapshot)


def run_queued_astra(targets, current):
    if not ASTRA_REQUEST.is_file() or ASTRA_ATTEMPT.exists():
        return
    request = json.loads(ASTRA_REQUEST.read_text(encoding="utf-8"))
    if request.get("date") != current.date().isoformat():
        return
    cli = OUTPUT.parent / "codex-astra-0.177.1" / "bin-dist" / "codex-x86_64-pc-windows-msvc.exe"
    ready = [
        (race_id, datetime.fromisoformat(row["deadline"])) for race_id, row in targets.items()
        if row["status"] == "captured"
    ]
    # 同じ朝のデータを使い、締切まで余裕のある最初の3件で初回試行する。
    ready = sorted((deadline, race_id) for race_id, deadline in ready if deadline > current + timedelta(minutes=12))
    deadlines = {race_id: deadline for deadline, race_id in ready[:3]}
    if deadlines:
        try:
            run_model_trial("codex", deadlines, live=True, codex_cli=cli, once_marker=ASTRA_ATTEMPT)
        except (OSError, ValueError, RuntimeError) as error:
            print(f"Astraの事前確認で停止しました: {type(error).__name__}")
    else:
        print("Astraの初回試行は、公式締切まで余裕のある対象がなく保留です。")


def strategies(entry):
    models = entry.get("picks", {})
    picks = {}
    agreements = set()
    for model, order in models.items():
        for rank, combo in enumerate(order[:3], 1):
            picks[f"{model}/{rank}"] = (combo,)
        for a, b in combinations(range(1, min(3, len(order)) + 1), 2):
            picks[f"{model}/{a}+{b}"] = order[a - 1], order[b - 1]
    for model, decision in entry.get("jev", {}).items():
        for rank, combo in enumerate(decision["picks"], 1):
            if combo:
                picks[f"jev/{model}/{rank}"] = (combo,)
    if len(models.get("codex", ())) >= 2:
        for names in (*combinations(RANK_MODELS, 2), tuple(RANK_MODELS)):
            for ranks in ((2,), (3,), (2, 3)):
                if any(len(models.get(model, ())) < max(ranks) for model in names):
                    continue
                key = f"agree/{'+'.join(names)}/{'-'.join(map(str, ranks))}"
                combo = agreed_pick(models, names, ranks)
                picks[key] = (combo,) if combo else picks["codex/2"]
                if combo:
                    agreements.add(key)
    return picks, agreements


def comparisons(targets, results):
    settled = sorted(
        (key for key, entry in targets.items() if key in results and entry["date"] == results[key]["date"]
         and valid_combo(results[key]["result"]) and math.isfinite(results[key]["payout"]) and results[key]["payout"] > 0),
        key=lambda key: (targets[key]["date"], targets[key]["deadline"] or "", key),
    )
    pools = {key: {} for key in PRIMARY}
    matches = {}
    for race_id in settled:
        picks, agreements = strategies(targets[race_id])
        for name, order in picks.items():
            pools.setdefault(name, {})[race_id] = order
        for name in agreements:
            matches.setdefault(name, []).append(race_id)
    primary_ids = [race_id for race_id in settled if all(race_id in pools[name] for name in PRIMARY)]
    by_strategy = {}
    for name, pool in pools.items():
        model, rank = name.rsplit("/", 1)
        # 一致とJev再順位付けは元2番手。2点方式は同モデルの1＋2。
        control = f"{model}/1+2" if "+" in rank else f"{model}/1"
        if name.startswith("jev/claude/"):
            control = "claude/2"
        elif name.startswith(("jev/", "agree/")):
            control = "codex/2"
        baseline = pools.get(control, {})
        common = [key for key in settled if key in pool and key in baseline]
        by_strategy[name] = {
            "vs": control, "available": len(pool), "same_races": len(common),
            "all_settled": summary_against(baseline, pool, settled, results),
            "both_available": summary_against(baseline, pool, common, results),
            "baseline_both_available": metrics(baseline, common, results),
        }
        if name.startswith("agree/"):
            matched = matches.get(name, [])
            by_strategy[name].update(
                matched=len(matched), changed=sum(pool[key] != baseline[key] for key in matched),
                on_matched=summary_against(baseline, pool, matched, results),
                baseline_on_matched=metrics(baseline, matched, results),
            )
    jev_common = {}
    for source in JEV_ARMS:
        names = [f"jev/{source}/{rank}" for rank in (1, 2, 3)]
        ids = [key for key in settled if all(key in pools.get(name, {}) for name in names)]
        jev_common[source] = {
            "same_races": len(ids),
            "ranks": {name: summary_against(pools.get(names[0], {}), pools.get(name, {}), ids, results) for name in names},
        }
    by_day = {}
    for race_id in primary_ids:
        day = results[race_id]["date"]
        daily = by_day.setdefault(day, {name: 0 for name in PRIMARY})
        for name in PRIMARY:
            flow = cashflow(pools[name][race_id], results[race_id])
            daily[name] += flow["return"] - flow["invest"]
    cumulative = {name: 0 for name in PRIMARY}
    timeline = []
    for day, daily in by_day.items():
        cumulative = {name: cumulative[name] + daily[name] for name in PRIMARY}
        timeline.append({"date": day, **cumulative})
    return {
        "target_races": len(targets), "captured": sum(row["status"] == "captured" for row in targets.values()),
        "capture_status_counts": dict(Counter(row["status"] for row in targets.values())),
        "settled": len(settled), "primary_common_races": len(primary_ids), "sample_goal": DECISION_SAMPLE,
        "primary_common": {name: summary_against(pools["codex/2"], pools[name], primary_ids, results) for name in PRIMARY},
        "by_strategy": by_strategy,
        "jev_three_ranks_common": jev_common,
        "primary_timeline": timeline,
        "venue_motor": boat_venue_motor.report(targets, settled, results),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", action="store_true", help="当日の締切前の予測を保存してから集計する")
    parser.add_argument("--queued-astra", action="store_true", help="指定日の承認済みAstra初回試行を一度だけ使う")
    args = parser.parse_args()
    results = load_results(DEFAULT_RESULTS)
    if args.capture:
        try:
            info = json.loads((PUBLIC / "daily_race_info.json").read_text(encoding="utf-8"))
            path = OUTPUT / "snapshots" / f"{datetime.now(JST).date()}.json"
            capture(path, info, results)
            if args.queued_astra and info["date"] == datetime.now(JST).date().isoformat() and path.exists():
                saved = json.loads(path.read_text(encoding="utf-8"))["targets"]
                run_queued_astra(saved, datetime.now(JST))
        except (OSError, ValueError, KeyError) as error:
            print(f"順位の保存に失敗しました（保存済み分の集計を続行）: {type(error).__name__}")
    targets = {}
    for file in sorted((OUTPUT / "snapshots").glob("????-??-??.json")):
        snapshot = json.loads(file.read_text(encoding="utf-8"))
        if snapshot["version"] == VERSION and snapshot["date"] >= START:
            targets.update({key: {**row, "date": snapshot["date"]} for key, row in snapshot["targets"].items()})
    report = comparisons(targets, results)
    pilot_results = TRIAL_OUTPUT / "official-pilot-results.json"
    final_pilot_results = results
    if pilot_results.exists():
        # 速報の着順・払戻を使い、CSVに載らない返還艇も個別試行では反映する。
        final_pilot_results = {**results, **json.loads(pilot_results.read_text(encoding="utf-8"))}
    model_pilots = trial_report(TRIAL_OUTPUT, final_pilot_results)
    now = datetime.now(JST)
    request = json.loads(ASTRA_REQUEST.read_text(encoding="utf-8")) if ASTRA_REQUEST.exists() else {}
    scheduled = request.get("date")
    write_output(OUTPUT / "latest.json", {
        "version": VERSION, "start": START, "updated_at": now.isoformat(),
        "pick_strategies": report, "model_pilots": model_pilots,
        "astra_scheduled_date": scheduled if scheduled and not ASTRA_ATTEMPT.exists() else None,
        "astra_schedule_expired": bool(scheduled and scheduled < now.date().isoformat()),
    })
    print(f"順位比較: 締切前保存 {report['captured']}/{report['target_races']}、主要4方式の共通確定 {report['primary_common_races']}")
    venue_motor = report["venue_motor"]
    print(f"当地・モーター比較: 締切前保存 {venue_motor['saved']}件、共通確定 {venue_motor['settled']}件")


if __name__ == "__main__":
    main()
