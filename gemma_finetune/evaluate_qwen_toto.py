"""toto専用Qwenアダプタを、時系列で分離したデータだけで評価する。"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
from collections import Counter
from datetime import datetime, timezone

MAX_SEQ = 1024
CHAT_TEMPLATE = "qwen3-instruct"
SYSTEM = (
    "あなたはサッカーtotoの1X2分類器です。入力は試合前に確定した統計だけです。"
    "ホーム勝はH、引分はD、アウェイ勝はAとして、説明やMarkdownを付けず"
    "必ず{\"pick\":\"H|D|A\"}のJSONだけを返してください。"
)
INSTRUCTION = "次の試合前データから90分終了時のH/D/Aを1つ予測してください。\n"
LABELS = ("H", "D", "A")


def read_rows(path: str, limit: int | None) -> list[dict]:
    rows: list[dict] = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
            if limit and len(rows) >= limit:
                break
    return rows


def parse_pick(text: str) -> str | None:
    """余計な文章が混ざってもpickだけを安全に取り出す。"""
    match = re.search(r'\"pick\"\s*:\s*\"([HDA])\"', text, re.IGNORECASE)
    if match:
        return match.group(1).upper()
    stripped = text.strip().upper()
    return stripped if stripped in LABELS else None


def make_prompt(tokenizer, instruction: str) -> str:
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": INSTRUCTION + instruction},
    ]
    try:
        return tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=False,
        )
    except TypeError:
        # 古いtokenizerでも同じ評価を続けられるようにする。
        return tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True
        )


def stats_pick(instruction: str) -> str:
    payload = json.loads(instruction)
    probabilities = payload["stats_probability"]
    return max(LABELS, key=lambda label: float(probabilities[label]))


def exact_mcnemar_p(qwen_only: int, stats_only: int) -> float:
    """同じ試合で一方だけ正解した件数から、両側の正確McNemar p値を返す。"""
    discordant = qwen_only + stats_only
    if discordant == 0:
        return 1.0
    smaller = min(qwen_only, stats_only)
    lower_tail = sum(math.comb(discordant, k) for k in range(smaller + 1)) / (
        2**discordant
    )
    return min(1.0, 2.0 * lower_tail)


def main() -> None:
    # UnslothはGPU評価を行うWSL環境でだけ必要。解析関数の単体テストはWindowsでも動かす。
    from unsloth import FastLanguageModel
    from unsloth.chat_templates import get_chat_template

    parser = argparse.ArgumentParser()
    parser.add_argument("--adapter", required=True)
    parser.add_argument("--data", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--batch-size", type=int, default=4)
    args = parser.parse_args()

    rows = read_rows(args.data, args.limit)
    if not rows:
        raise ValueError("評価データが0件です")

    print(f"評価データ: {len(rows)}件", flush=True)
    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.adapter,
        max_seq_length=MAX_SEQ,
        load_in_4bit=True,
    )
    tokenizer = get_chat_template(tokenizer, chat_template=CHAT_TEMPLATE)
    tokenizer.padding_side = "left"
    FastLanguageModel.for_inference(model)

    predictions: list[dict] = []
    for start in range(0, len(rows), args.batch_size):
        batch = rows[start : start + args.batch_size]
        prompts = [make_prompt(tokenizer, row["instruction"]) for row in batch]
        encoded = tokenizer(
            prompts,
            return_tensors="pt",
            padding=True,
            truncation=True,
            max_length=MAX_SEQ,
        ).to(model.device)
        generated = model.generate(
            **encoded,
            max_new_tokens=24,
            do_sample=False,
            use_cache=True,
            pad_token_id=tokenizer.eos_token_id,
        )
        suffix = generated[:, encoded["input_ids"].shape[1] :]
        decoded = tokenizer.batch_decode(suffix, skip_special_tokens=True)

        for row, raw_prediction in zip(batch, decoded):
            actual = parse_pick(row["output"])
            predicted = parse_pick(raw_prediction)
            baseline = stats_pick(row["instruction"])
            predictions.append(
                {
                    "match_id": row.get("match_id"),
                    "actual": actual,
                    "qwen_pick": predicted,
                    "stats_pick": baseline,
                    "qwen_correct": predicted == actual if predicted else False,
                    "stats_correct": baseline == actual,
                    "raw_prediction": raw_prediction.strip(),
                }
            )
        print(f"進捗: {len(predictions)}/{len(rows)}", flush=True)

    valid = [row for row in predictions if row["qwen_pick"] in LABELS]
    qwen_correct = sum(row["qwen_correct"] for row in valid)
    stats_correct = sum(row["stats_correct"] for row in predictions)
    paired_stats_correct = sum(row["stats_correct"] for row in valid)
    qwen_only = sum(
        row["qwen_correct"] and not row["stats_correct"] for row in valid
    )
    stats_only = sum(
        row["stats_correct"] and not row["qwen_correct"] for row in valid
    )
    agreement = sum(
        row["qwen_pick"] == row["stats_pick"] for row in valid
    )
    result = {
        "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        "adapter": args.adapter,
        "data": args.data,
        "total": len(predictions),
        "valid_predictions": len(valid),
        "coverage": len(valid) / len(predictions),
        "qwen_correct": qwen_correct,
        "qwen_accuracy": qwen_correct / len(valid) if valid else 0.0,
        "stats_correct": stats_correct,
        "stats_accuracy": stats_correct / len(predictions),
        "paired_accuracy_difference": (
            (qwen_correct - paired_stats_correct) / len(valid) if valid else 0.0
        ),
        "paired_qwen_only_correct": qwen_only,
        "paired_stats_only_correct": stats_only,
        "paired_mcnemar_exact_p": exact_mcnemar_p(qwen_only, stats_only),
        "qwen_stats_agreement": agreement / len(valid) if valid else 0.0,
        "qwen_pick_counts": dict(Counter(row["qwen_pick"] for row in valid)),
        "actual_counts": dict(Counter(row["actual"] for row in predictions)),
        "predictions": predictions,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(
        "評価完了: "
        f"Qwen {result['qwen_accuracy']:.1%} "
        f"(coverage {result['coverage']:.1%}) / "
        f"統計 {result['stats_accuracy']:.1%}",
        flush=True,
    )
    print(f"保存: {args.out}", flush=True)


if __name__ == "__main__":
    main()
