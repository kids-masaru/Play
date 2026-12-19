"""toto専用Qwenの時系列分割済みSFT教材を作る。

入力には試合前に得られる情報だけを入れ、正解H/D/Aはassistant出力だけに置く。
教師AIの予想は使わず、実際の試合結果を教師ラベルにする。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd

from predict_stats import StatsModel


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass


ROOT = Path(__file__).resolve().parent
DEFAULT_INPUT = ROOT / "data" / "jleague_matches.csv"
DEFAULT_OUTPUT = ROOT / "qwen_data"
DATASET_VERSION = "toto_qwen_sft_v1"


def split_name(date: str) -> str | None:
    if "2018-01-01" <= date < "2024-01-01":
        return "train_2018_2023"
    if "2024-01-01" <= date < "2025-01-01":
        return "validation_2024"
    if "2025-01-01" <= date < "2026-01-01":
        return "holdout_2025"
    if "2026-01-01" <= date < "2027-01-01":
        return "final_holdout_2026"
    return None


def team_outcome(row, team: str) -> str:
    if row["result"] == "D":
        return "D"
    won = (row["home"] == team and row["result"] == "H") or (
        row["away"] == team and row["result"] == "A"
    )
    return "W" if won else "L"


def build_examples(frame: pd.DataFrame) -> dict[str, list[dict]]:
    settled = frame[frame["result"].isin(["H", "D", "A"])].copy()
    settled["date"] = settled["date"].astype(str)
    settled = settled.sort_values(["date", "kickoff"], na_position="last").reset_index(drop=True)
    model = StatsModel().fit(settled)
    forms: dict[str, list[str]] = defaultdict(list)
    output: dict[str, list[dict]] = defaultdict(list)

    for date, day_rows in settled.groupby("date", sort=False):
        date = str(date)
        split = split_name(date)
        if split:
            # 同日内の開始順に関係なく、前日までの結果だけで全試合を教材化する。
            for _, row in day_rows.iterrows():
                prediction = model.predict(row["home"], row["away"], date)
                features = {
                    "dataset_version": DATASET_VERSION,
                    "date": date,
                    "league": str(row.get("league") or ""),
                    "home": str(row["home"]),
                    "away": str(row["away"]),
                    "home_recent_form": "".join(forms[str(row["home"])][-5:]) or "none",
                    "away_recent_form": "".join(forms[str(row["away"])][-5:]) or "none",
                    "stats_probability": {
                        "H": round(prediction["p_H"], 5),
                        "D": round(prediction["p_D"], 5),
                        "A": round(prediction["p_A"], 5),
                    },
                    "expected_goals": {
                        "home": round(prediction["lam_h"], 4),
                        "away": round(prediction["lam_a"], 4),
                    },
                    "elo": {
                        "home": round(prediction["elo_home"], 1),
                        "away": round(prediction["elo_away"], 1),
                    },
                    "head_to_head_before_match": prediction["h2h"],
                }
                output[split].append(
                    {
                        "instruction": json.dumps(
                            features, ensure_ascii=False, separators=(",", ":")
                        ),
                        "output": json.dumps(
                            {"pick": str(row["result"])},
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        "match_id": f"{date}|{row['home']}|{row['away']}",
                    }
                )

        # その日の教材をすべて作った後で、翌日以降用のフォームへ反映する。
        for _, row in day_rows.iterrows():
            forms[str(row["home"])].append(team_outcome(row, str(row["home"])))
            forms[str(row["away"])].append(team_outcome(row, str(row["away"])))

    return dict(output)


def balance_training_rows(rows: list[dict], seed: int = 42) -> list[dict]:
    """H/D/Aの少数クラスを決定的に複製し、検証用ではなく学習用だけを均衡化する。"""
    groups: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        label = str(json.loads(row["output"]).get("pick") or "")
        if label in {"H", "D", "A"}:
            groups[label].append(row)
    if any(not groups[label] for label in ("H", "D", "A")):
        raise ValueError("H/D/Aのいずれかが0件のため均衡化できません")

    target = max(len(groups[label]) for label in ("H", "D", "A"))
    rng = random.Random(seed)
    balanced: list[dict] = []
    for label in ("H", "D", "A"):
        group = groups[label]
        repeats, remainder = divmod(target, len(group))
        balanced.extend(group * repeats)
        if remainder:
            balanced.extend(rng.sample(group, remainder))
    rng.shuffle(balanced)
    counts = Counter(json.loads(row["output"])["pick"] for row in balanced)
    if len(set(counts.values())) != 1:
        raise AssertionError(f"均衡化後の件数が一致しません: {dict(counts)}")
    return balanced


def write_dataset(output_dir: Path, datasets: dict[str, list[dict]]) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    metadata = {"dataset_version": DATASET_VERSION, "splits": {}}
    for split, rows in datasets.items():
        path = output_dir / f"{split}.jsonl"
        digest = hashlib.sha256()
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            for row in rows:
                line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                handle.write(line)
                digest.update(line.encode("utf-8"))
        metadata["splits"][split] = {
            "file": path.name,
            "rows": len(rows),
            "sha256": digest.hexdigest(),
            "first_match_id": rows[0]["match_id"] if rows else "",
            "last_match_id": rows[-1]["match_id"] if rows else "",
        }
    metadata_path = output_dir / "metadata.json"
    temp_path = metadata_path.with_suffix(".json.tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(metadata, handle, ensure_ascii=False, indent=2)
    os.replace(temp_path, metadata_path)
    return metadata


def main() -> int:
    parser = argparse.ArgumentParser(description="toto専用Qwen教材の生成")
    parser.add_argument("--input", default=str(DEFAULT_INPUT))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    args = parser.parse_args()
    frame = pd.read_csv(args.input, dtype={"date": str})
    datasets = build_examples(frame)
    datasets["train_2018_2023_balanced"] = balance_training_rows(
        datasets["train_2018_2023"]
    )
    metadata = write_dataset(Path(args.output), datasets)
    print(json.dumps(metadata, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

