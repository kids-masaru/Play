"""toto公式の投票率を取得し、販売中回の試合へ独立市場データとして追加する。"""

from __future__ import annotations

import argparse
import glob
import io
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, ValueError):
    pass


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
VOTE_URL = (
    "https://store.toto-dream.com/dcs/subos/screen/pi09/spin003/"
    "PGSPIN00301InitVoteRate.form?commodityId=01&holdCntId={round_no}"
)
HEADERS = {"User-Agent": "Mozilla/5.0 (Play toto vote-rate collector)"}


def _clean_cell(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).replace("\u3000", " ").strip()


def parse_vote_rates(html: str) -> dict[str, dict[str, float]]:
    """公式表から試合番号ごとのH/D/A投票率を0〜1で返す。"""

    parsed: dict[str, dict[str, float]] = {}
    for table in pd.read_html(io.StringIO(html)):
        for _, row in table.iterrows():
            cells = [_clean_cell(value) for value in row.tolist()]
            joined = " | ".join(cell for cell in cells if cell)
            percentages = [float(value) / 100.0 for value in re.findall(r"(\d+(?:\.\d+)?)\s*%", joined)]
            if len(percentages) != 3:
                continue
            number = next(
                (cell for cell in cells if re.fullmatch(r"(?:[1-9]|1[0-3])", cell)),
                "",
            )
            if not number:
                continue
            total = sum(percentages)
            if not 0.98 <= total <= 1.02:
                continue
            parsed[number] = {
                "p_H": round(percentages[0] / total, 6),
                "p_D": round(percentages[1] / total, 6),
                "p_A": round(percentages[2] / total, 6),
            }
    return parsed


def fetch_vote_rates(round_no: int) -> dict[str, dict[str, float]]:
    response = requests.get(
        VOTE_URL.format(round_no=round_no), headers=HEADERS, timeout=30
    )
    response.raise_for_status()
    response.encoding = "utf-8"
    return parse_vote_rates(response.text)


def attach_vote_rates(round_data: dict, rates: dict[str, dict[str, float]]) -> int:
    """toto本体の試合へ投票率を追加する。mini等は一括予測時に同カードへ統合される。"""

    section = (round_data.get("kuji") or {}).get("toto") or {}
    attached = 0
    for index, match in enumerate(section.get("matches", []), start=1):
        number = str(match.get("no") or index).strip()
        rate = rates.get(number)
        if not rate:
            continue
        match["vote_rates"] = {
            **rate,
            "source": "toto_official_vote_rate",
            "captured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        attached += 1
    return attached


def round_paths(round_numbers: list[int]) -> list[Path]:
    if round_numbers:
        return [DATA_DIR / f"round_{number}.json" for number in round_numbers]
    return [Path(path) for path in sorted(glob.glob(str(DATA_DIR / "round_*.json")))]


def update_round(path: Path) -> bool:
    if not path.exists():
        print(f"  [WARN] 回号ファイルがありません: {path.name}")
        return False
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    round_no = int(data.get("round") or 0)
    if not round_no or not (data.get("kuji") or {}).get("toto"):
        return False
    rates = fetch_vote_rates(round_no)
    attached = attach_vote_rates(data, rates)
    if not attached:
        print(f"  [WARN] 第{round_no}回の投票率を解析できませんでした")
        return False
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.replace(temp_path, path)
    print(f"  第{round_no}回: 公式投票率 {attached}試合を保存")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="toto公式投票率の取得")
    parser.add_argument("round", nargs="*", type=int)
    args = parser.parse_args()
    updated = 0
    for path in round_paths(args.round):
        try:
            updated += int(update_round(path))
        except Exception as exc:
            print(f"  [WARN] {path.name}: 投票率取得失敗（既存データで続行）: {exc}")
    print(f"投票率を{updated}回分更新しました。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

