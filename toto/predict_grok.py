"""xAI Grokでtotoの全対象試合を一括予測する。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any
from urllib import error, request

from model_feedback import PICK_GUIDANCE, STRATEGY_VERSION, load_model_feedback, match_key
from runtime_env import get_runtime_value
from predict_gemini import (
    build_context,
    collect_unique_matches,
    load_stats_model,
    parse_batch_response,
    validate_batch_predictions,
)


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
API_URL = "https://api.x.ai/v1/chat/completions"
MODEL_NAME = os.environ.get("GROK_TOTO_MODEL", os.environ.get("GROK_MODEL", "grok-4.5"))


def configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def is_on_sale(round_data: dict[str, Any]) -> bool:
    """締切日が今日以降の回だけ、後付けではない予測を許可する。"""
    today = date.today().isoformat()
    deadlines = [
        str(section.get("deadline", ""))[:10]
        for section in (round_data.get("kuji") or {}).values()
        if section and section.get("deadline")
    ]
    return any(deadline >= today for deadline in deadlines)


def build_prompt(matches: list[dict[str, Any]], feedback: dict[str, Any]) -> str:
    return f"""あなたはGrokです。日本のtoto予測比較に参加します。
これは評価用シミュレーションであり、実際の購入を勧めるものではありません。

各試合を独立にH（ホーム勝）/D（引分）/A（アウェイ勝）から1つ選んでください。
stats_modelは対象試合より前のJリーグ結果だけで作った参考確率です。

{PICK_GUIDANCE}

MODEL_FEEDBACKは対象回より前に確定したGrok自身の予測だけです。他モデルの予測はありません。
回答は説明文やMarkdownを付けず、次の形のJSONだけにしてください。
{{"predictions":[{{"match_key":"入力と完全一致","pick":"H|D|A",
"confidence":"高|中|低","reasoning":"日本語で簡潔に理由"}}]}}

MATCH_DATA_JSON:
{json.dumps(matches, ensure_ascii=False, separators=(",", ":"))}

MODEL_FEEDBACK:
{json.dumps(feedback, ensure_ascii=False, separators=(",", ":"))}
"""


def call_grok(prompt: str, api_key: str) -> str:
    """xAI公式APIを1回呼び、回答本文を返す。"""
    body = json.dumps(
        {
            "model": MODEL_NAME,
            "messages": [{"role": "user", "content": prompt}],
            "reasoning_effort": "low",
            "temperature": 0.2,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    api_request = request.Request(
        API_URL,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with request.urlopen(api_request, timeout=180) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return str(payload["choices"][0]["message"]["content"])
    except (error.HTTPError, error.URLError, KeyError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Grok APIエラー: {exc}") from exc


def prepare_matches(round_data: dict[str, Any], stats: Any) -> list[dict[str, Any]]:
    prepared = []
    for item in collect_unique_matches(round_data):
        _, stat_out = build_context(item, stats)
        prepared.append(
            {
                "match_key": match_key(item),
                "date": item.get("date", ""),
                "kickoff": item.get("kickoff", ""),
                "home": item.get("home", ""),
                "away": item.get("away", ""),
                "stats_model": stat_out,
            }
        )
    return prepared


def main() -> int:
    configure_console()
    parser = argparse.ArgumentParser(description="Grokでtotoの1X2予測を一括生成")
    parser.add_argument("round", type=int, help="totoの回号")
    parser.add_argument("--dry-run", action="store_true", help="APIを呼ばず入力だけ確認")
    parser.add_argument("--force", action="store_true", help="販売中の既存予測も作り直す")
    args = parser.parse_args()

    round_path = DATA_DIR / f"round_{args.round}.json"
    if not round_path.is_file():
        raise FileNotFoundError(f"対象データがありません: {round_path}")
    round_data = load_json(round_path)
    if not is_on_sale(round_data):
        raise ValueError(f"第{args.round}回は販売終了済みのため、後付け予測しません。")

    output_path = DATA_DIR / f"grok_round_{args.round}.json"
    if output_path.is_file() and not args.force:
        existing = load_json(output_path)
        if existing.get("predictions"):
            print(f"Grok予測は生成済みです: {output_path}")
            return 0

    matches = prepare_matches(round_data, load_stats_model())
    expected = {item["match_key"]: item for item in matches}
    feedback = load_model_feedback(DATA_DIR, args.round, "grok")
    prompt = build_prompt(matches, feedback)
    print(f"=== toto Grok予測 第{args.round}回 ===")
    print(f"対象 {len(matches)}試合 / 過去フィードバック {feedback['settled_predictions']}試合")
    if args.dry_run:
        print("DRY-RUN: 入力・時系列ガード・一括プロンプト生成は正常です。")
        return 0

    api_key = get_runtime_value("XAI_API_KEY")
    if not api_key:
        raise RuntimeError("環境変数 XAI_API_KEY が未設定です。")
    batch = validate_batch_predictions(parse_batch_response(call_grok(prompt, api_key)), expected)
    predictions = []
    for item in matches:
        result = batch[item["match_key"]]
        predictions.append(
            {
                "date": item["date"],
                "home": item["home"],
                "away": item["away"],
                "kickoff": item["kickoff"],
                **result,
                "stats": item["stats_model"],
            }
        )
    output = {
        "round": args.round,
        "model": MODEL_NAME,
        "strategy_version": STRATEGY_VERSION,
        "generated_date": date.today().isoformat(),
        "feedback_settled_count": feedback["settled_predictions"],
        "predictions": predictions,
    }
    with output_path.open("w", encoding="utf-8") as handle:
        json.dump(output, handle, ensure_ascii=False, indent=2)
    print(f"完了: {output_path} ({len(predictions)}試合 / API 1回)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        raise SystemExit(1)
