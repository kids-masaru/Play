"""同じ入力でボート予測モデルを2つだけ呼び、締切後にローカルで採点する。"""

from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from analysis.boat_research_metrics import PUBLIC, metrics, summary_against, valid_combo
from codex_learning import learning_context_for_prompt
from generate_claude_predictions import _extract_structured_output, _load_schema, find_claude_cli
from generate_codex_predictions import SCHEMA_JSON, compact_race, find_codex_cli, validate_prediction
from jev_pairing_performance import DEFAULT_RESULTS, load_results


ROOT = PUBLIC.parents[2]
OUTPUT = ROOT / "tmp" / "boat-model-trial"
JST = timezone(timedelta(hours=9))
PAIRS = {
    "codex": (None, "gpt-6.3-astra"),  # Noneは現行コードと同じCLI既定
    "claude": ("claude-sonnet-5-5", "claude-opus-5-5"),
    "gemini": ("gemini-3.6-flash", "gemini-4-neon"),
}
MAX_RACES = 5
MAX_PROMPT_BYTES = 32_000
TRIAL_VERSION = "boat_model_trial_v1"


def now():
    return datetime.now(JST)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def save_once(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)


def ordered_picks(payload, expected):
    rows = {}
    duplicates = set()
    for item in payload["predictions"]:
        try:
            race_id, picks, _ = validate_prediction(item, expected)
        except (AttributeError, TypeError, ValueError):
            continue
        if race_id in rows:
            duplicates.add(race_id)
        rows[race_id] = picks
    return {race_id: picks for race_id, picks in rows.items() if race_id not in duplicates}


def prepare(family, deadlines):
    info = json.loads((PUBLIC / "daily_race_info.json").read_text(encoding="utf-8"))
    current = now()
    day = current.date().isoformat()
    if info.get("date") != day:
        raise ValueError("当日分の朝データが必要です。")
    observed = datetime.fromisoformat(info["generated_at"])
    observed = observed.replace(tzinfo=JST) if observed.tzinfo is None else observed.astimezone(JST)
    if observed.date() != current.date() or observed > current:
        raise ValueError("朝データの作成時刻を確認できません。")
    available = {str(row["race_id"]): row for row in info["races"]}
    races = []
    for race_id, deadline in deadlines.items():
        raw = available.get(race_id)
        if raw is None or raw.get("date") != day:
            raise ValueError(f"当日の朝データに対象レースがありません: {race_id}")
        if deadline <= current + timedelta(minutes=4):
            raise ValueError(f"締切まで4分を超える余裕が必要です: {race_id}")
        race = compact_race(raw)
        # 比較に必要な項目だけを渡し、選手名・選手ID・既存AIの回答は含めない。
        race["boats"] = [
            {key: boat.get(key) for key in ("lane", "rank", "win_rate", "motor_no", "weight", "tilt", "ex_time")}
            for boat in race["boats"]
        ]
        race["popular_odds"] = [
            {key: item.get(key) for key in ("combo", "odds")} for item in race["popular_odds"][:20]
        ]
        races.append(race)
    context = json.loads((PUBLIC / f"{family}_learning_summary.json").read_text(encoding="utf-8"))
    if context.get("target_date") != day or context.get("model_key") != family:
        raise ValueError("当日分のモデル別学習サマリが必要です。")
    context = learning_context_for_prompt(context, set(deadlines))
    # 生成時刻と同様、履歴がこの対象日向けであることを同一入力へ残す。
    # 既存の予測行や、後から確定した結果は読み込まず、凍結した朝データを共有する。
    prompt = (
        "This is an offline Japanese boat-race prediction benchmark. "
        "Use only the supplied pre-race data and historical summaries. "
        "Do not access tools, files or the internet. For each race_id, return exactly five distinct "
        "trifecta finish orders from most to least likely, each with three distinct lanes from 1 to 6. "
        "Each race_id must appear once. Include a concise Japanese explanation.\n"
        + json.dumps({"races": races, "history": context}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )
    if len(prompt.encode()) > MAX_PROMPT_BYTES:
        raise ValueError("試行の入力上限を超えています。対象レース数を減らしてください。")
    return observed.isoformat(), prompt


def cli_call(command, prompt, cwd, timeout, family):
    env = None
    if family == "codex":
        # 比較は既存のChatGPTログイン枠で行う。APIキーでの課金に切り替えない。
        env = {key: value for key, value in os.environ.items()
               if key.upper() not in {"OPENAI_API_KEY", "CODEX_API_KEY"}}
    completed = subprocess.run(
        command, input=prompt, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", errors="replace", cwd=cwd, timeout=timeout, check=False, env=env,
    )
    if completed.returncode:
        body = completed.stderr + completed.stdout
        for message, pattern in (
            ("usage_limit", r"429|weekly limit|usage limit|rate.limit|quota"),
            ("login_required", r"not logged in|login required|not authenticated|unauthorized|failed to read auth|401"),
            ("network_unavailable", r"connect|network|dns|timed out"),
            ("model_unavailable", r"model.*(?:not found|unavailable|not supported|does not exist)"),
        ):
            if re.search(pattern, body, re.IGNORECASE):
                raise RuntimeError(message)
        raise RuntimeError(f"{family}_exit_{completed.returncode}")
    return completed.stdout


def call_trial(family, model, prompt, timeout, cli, budget):
    if family == "gemini":
        schema = _load_schema()
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json", "responseJsonSchema": schema,
                "maxOutputTokens": 2048, "thinkingConfig": {"thinkingLevel": "low"},
            },
        }
        request = Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "x-goog-api-key": os.environ["GEMINI_API_KEY"]},
        )
        with urlopen(request, timeout=timeout) as response:
            envelope = json.load(response)
        parts = envelope["candidates"][0]["content"]["parts"]
        answer = json.loads("".join(part.get("text", "") for part in parts if not part.get("thought")))
        return answer, envelope.get("modelVersion"), envelope.get("usageMetadata"), None

    # リポジトリ外の空ディレクトリを渡し、プロジェクトのフックや構成を読み込ませない。
    with tempfile.TemporaryDirectory(prefix="play-model-trial-") as work:
        if family == "claude":
            command = [
                cli, "-p", "--safe-mode", "--no-session-persistence", "--output-format", "json",
                "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                "--no-chrome", "--max-turns", "1", "--effort", "medium",
                "--max-budget-usd", str(budget), "--model", model,
                "--json-schema", json.dumps(_load_schema(), separators=(",", ":")),
            ]
            stdout = cli_call(command, prompt, work, timeout, family)
            envelope = json.loads(stdout)
            if envelope.get("is_error"):
                raise RuntimeError("claude_response_error")
            usage = envelope.get("modelUsage") or {}
            resolved = next(iter(usage)) if len(usage) == 1 else None
            return _extract_structured_output(stdout), resolved, usage, envelope.get("total_cost_usd")
        path = Path(work) / "result.json"
        command = [
            cli, "--sandbox", "read-only", "--ask-for-approval", "never", "exec",
            "--ignore-user-config", "--ignore-rules", "--ephemeral", "--skip-git-repo-check",
            "--json", "--output-schema", str(SCHEMA_JSON), "--output-last-message", str(path),
        ]
        if model:
            command.extend(["--model", model])
        stdout = cli_call([*command, "-"], prompt, work, timeout, family)
        events = [json.loads(line) for line in stdout.splitlines() if line.startswith("{")]
        completed = next((event for event in reversed(events) if event.get("type") == "turn.completed"), {})
        return json.loads(path.read_text(encoding="utf-8")), None, completed.get("usage"), None


def score(path):
    record = json.loads(path.read_text(encoding="utf-8"))
    return score_record(record, load_results(DEFAULT_RESULTS))


def score_record(record, results):
    arms = [record["arms"].get(name, {}) for name in ("control", "challenger")]
    expected = record["deadlines"]
    settled = sorted(
        (key for key in expected if key in results and results[key]["date"] == expected[key][:10]
         and valid_combo(results[key]["result"])
         and math.isfinite(results[key]["payout"]) and results[key]["payout"] > 0),
        key=lambda key: (expected[key], key),
    )
    baseline, challenger = (arm.get("picks", {}) for arm in arms)
    common = [key for key in settled if key in baseline and key in challenger]
    predicted = baseline.keys() & challenger.keys()
    # 同じ順位や同じ点数を比較し、5点全体の採点も残す。
    by_rank = {}
    for indices in ((0,), (1,), (2,), (0, 1), (0, 2), (1, 2)):
        left = {key: tuple(picks[index] for index in indices) for key, picks in baseline.items()}
        right = {key: tuple(picks[index] for index in indices) for key, picks in challenger.items()}
        by_rank["+".join(str(index + 1) for index in indices)] = {
            "control": metrics(left, common, results),
            "challenger": summary_against(left, right, common, results),
            "disagreed_predictions": sum(set(left[key]) != set(right[key]) for key in predicted),
        }
    return {
        "target_races": len(expected), "settled": len(settled), "common": len(common),
        "both_predicted_races": len(predicted),
        "five_pick_set_disagreements": sum(set(baseline[key]) != set(challenger[key]) for key in predicted),
        "all_settled": {"control": metrics(baseline, settled, results),
                        "challenger": summary_against(baseline, challenger, settled, results)},
        "both_predicted": {"control": metrics(baseline, common, results),
                           "challenger": summary_against(baseline, challenger, common, results)},
        "by_rank_both_predicted": by_rank,
    }


def trial_report(directory, results):
    reports = []
    groups = {}
    for path in sorted(directory.glob("*.json")):
        if not re.fullmatch(r"\d{8}T\d+-(codex|claude|gemini)\.json", path.name):
            continue
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("trial_version") != TRIAL_VERSION:
            continue
        arms = record["arms"]
        reports.append({
            "run": path.stem, "family": record["family"], "input_sha256": record["input_sha256"],
            "date": record["source_time"][:10] if record.get("source_time") else None,
            "arms": {
                name: {key: arm.get(key) for key in (
                    "requested_model", "resolved_model", "status", "finished_at", "elapsed_seconds", "reported_cost_usd",
                )} | {"predicted": len(arm["picks"])}
                for name, arm in arms.items()
            },
            **score_record(record, results),
        })
        # 応答モデル名とスキーマが同じ試行だけを束ねる。再実行で同一レースを増やさない。
        resolved = tuple(arms.get(name, {}).get("resolved_model") for name in ("control", "challenger"))
        if not all(resolved) or any(arm.get("status") == "unconfirmed_model" for arm in arms.values()):
            continue
        key = (record["family"], record["schema_sha256"], *resolved)
        group = groups.setdefault(key, {"deadlines": {}, "arms": {name: {"picks": {}} for name in arms}})
        for race_id in record["deadlines"].keys() - group["deadlines"].keys():
            group["deadlines"][race_id] = record["deadlines"][race_id]
            for name, arm in arms.items():
                if race_id in arm["picks"]:
                    group["arms"][name]["picks"][race_id] = arm["picks"][race_id]
    return {
        "runs": reports,
        "by_confirmed_pair": [
            {"family": family, "schema_sha256": schema, "control_model": control,
             "challenger_model": challenger, **score_record(group, results)}
            for (family, schema, control, challenger), group in groups.items()
        ],
    }


def run(family, deadlines, *, live=False, codex_cli=None, once_marker=None):
    source_time, prompt = prepare(family, deadlines)
    schema_hash = digest(SCHEMA_JSON.read_text(encoding="utf-8"))
    models = PAIRS[family]
    if family == "codex":
        models = (os.environ.get("CODEX_PREDICTION_MODEL", "").strip() or None, models[1])
    record = {
        "trial_version": TRIAL_VERSION,
        "family": family, "models": models, "source_time": source_time,
        "input_sha256": digest(prompt), "schema_sha256": schema_hash, "deadlines": {
            key: value.isoformat() for key, value in deadlines.items()
        }, "arms": {},
    }
    if not live:
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0

    clis = (None, None)
    if family == "claude":
        clis = (find_claude_cli(),) * 2
    elif family == "codex":
        current = find_codex_cli()
        challenger = str(codex_cli.resolve()) if codex_cli else current
        clis = (current, challenger)
        versions = [cli_call([cli, "--version"], "", ROOT, 10, family).strip() for cli in clis]
        version = versions[1]
        match = re.search(r"\b(\d+)\.(\d+)\.(\d+)", version)
        if not match or tuple(map(int, match.groups())) < (0, 177, 1):
            raise ValueError(f"Astra 6.3はCodex CLI 0.177.1以上が必要です: {version}")
        record["cli_versions"] = dict(zip(("control", "challenger"), versions, strict=True))
        login = cli_call([challenger, "login", "status"], "", ROOT, 10, family)
        if "logged in using chatgpt" not in login.lower():
            raise ValueError("ChatGPTのCodexログインを確認できません。")
    elif not os.environ.get("GEMINI_API_KEY"):
        raise ValueError("Geminiの試行には、このプロセスに設定されたAPIキーとNeonを使える課金枠が必要です。")

    started = now()
    record["started_at"] = started.isoformat()
    path = OUTPUT / f"{started:%Y%m%dT%H%M%S%f}-{family}.json"
    if min(deadlines.values()) <= started + timedelta(minutes=4):
        raise ValueError("事前確認後、対象レースの締切まで4分を超える余裕が必要です。")
    save_once(path.with_suffix(".input.json"), {**record, "prompt": prompt})
    if once_marker is not None:
        # 異常終了や同時に起動した場合も、外部送信を繰り返さない。
        save_once(once_marker, {"started_at": started.isoformat(), "run": path.stem})
    min_deadline = min(deadlines.values())
    for name, model, cli in zip(("control", "challenger"), models, clis, strict=True):
        call_start = now()
        timeout = min(95, int((min_deadline - call_start).total_seconds()) - 10)
        arm = {"requested_model": model, "status": "not_started", "picks": {}}
        record["arms"][name] = arm
        if timeout <= 0:
            continue
        try:
            payload, resolved, usage, cost = call_trial(family, model, prompt, timeout, cli, 0.25)
            completed = now()
            picks = ordered_picks(payload, set(deadlines))
            arm.update(
                status="ok", resolved_model=resolved, usage=usage, reported_cost_usd=cost,
                picks={key: value for key, value in picks.items() if completed < deadlines[key]},
            )
            if len(arm["picks"]) != len(deadlines):
                arm["status"] = "incomplete"
            if family == "claude" and resolved != model:
                arm.update(status="unconfirmed_model", picks={})
        except HTTPError as error:
            arm.update(status=f"http_{error.code}")
        except RuntimeError as error:
            arm.update(status=str(error) if re.fullmatch(r"[a-z0-9_]+", str(error)) else type(error).__name__)
        except (OSError, ValueError, KeyError, IndexError, subprocess.TimeoutExpired) as error:
            arm.update(status=type(error).__name__)
        arm["finished_at"] = now().isoformat()
        arm["elapsed_seconds"] = round((now() - call_start).total_seconds(), 2)
    save_once(path, record)
    statuses = {name: (arm["status"], len(arm["picks"])) for name, arm in record["arms"].items()}
    print(json.dumps({"saved": str(path), "arms": statuses}, ensure_ascii=False))
    return 0 if all(status == "ok" for status, _ in statuses.values()) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--family", choices=PAIRS)
    parser.add_argument("--race", action="append", metavar="RACE_ID=HH:MM", default=[], help="公式締切 JST。最大5レース")
    parser.add_argument("--live", action="store_true", help="2回まで実モデルを呼んでローカルに保存")
    parser.add_argument("--codex-cli", type=Path, help="比較用Codex CLIへのパス")
    parser.add_argument("--score", type=Path, help="保存済み試行を採点")
    args = parser.parse_args()
    if args.score:
        print(json.dumps(score(args.score), ensure_ascii=False, indent=2))
        return 0
    if not args.family or not 1 <= len(args.race) <= MAX_RACES:
        parser.error("比較するモデル系列と1〜5レースを指定してください。")
    try:
        day = now().date()
        deadlines = {
            key: datetime.combine(day, time.fromisoformat(clock), JST)
            for key, clock in (value.rsplit("=", 1) for value in args.race)
        }
        if len(deadlines) != len(args.race):
            raise ValueError("重複レースは指定できません。")
        return run(args.family, deadlines, live=args.live, codex_cli=args.codex_cli)
    except (OSError, ValueError, KeyError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
