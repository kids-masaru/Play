"""Gemini API で toto 対象試合の 1X2 を予測する。(F3 / T5)

入力: toto/data/round_<回号>.json  （fetch_toto_round.py の出力）
出力: toto/data/gemini_round_<回号>.json
  { round, model, generated_date, predictions: [ {date,home,away,kickoff,
      pick(H/D/A), confidence(高/中/低), reasoning, stats(任意)} ] }

予測単位は「回号内の全ユニーク試合」(toto/mini-A/mini-B/goal3 の和集合)。
Jリーグの対戦なら統計モデル(predict_stats)の確率と直近フォームを材料として渡す。
国際試合(代表)等で履歴が無い場合は、Gemini の一般知識のみで推論させる。

必要: 環境変数 GEMINI_API_KEY（既存ボートと同じく credentials.env で設定し、
      バッチ実行時に環境へ展開される。本スクリプトは .env を直接読まない）

CLI:
  python toto/predict_gemini.py                 # 販売中の round_*.json を全て予測
  python toto/predict_gemini.py 1635            # 回号を指定
  python toto/predict_gemini.py 1635 --dry-run  # API を呼ばずプロンプトと材料を確認
"""
import os
import sys
import io
import re
import json
import glob
import time
import datetime
from pathlib import Path

from model_feedback import PICK_GUIDANCE, STRATEGY_VERSION, load_model_feedback, match_key
from runtime_env import get_runtime_value
import unicodedata
import pandas as pd

# Windows cmd の cp932 stdout 対策（reconfigure は冪等で、import先の同種処理と衝突しない）
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")
MATCHES_CSV = os.path.join(DATA_DIR, "jleague_matches.csv")

MODEL_NAME = os.environ.get("GEMINI_MODEL", "gemini-3.6-flash")
KUJI_ORDER = ["toto", "mini_a", "mini_b", "goal3"]

# toto公式とJリーグ履歴CSVで異なる代表的なチーム表記。
# 部分一致では吸収できない略称だけを明示し、誤ったチームへの対応づけを防ぐ。
TEAM_ALIASES = {
    "水戸ホーリーホック": "水戸",
    "清水エスパルス": "清水",
    "横浜F・マリノス": "横浜FM",
    "ヴィッセル神戸": "神戸",
    "FC東京": "FC東京",
    "アビスパ福岡": "福岡",
    "セレッソ大阪": "C大阪",
    "川崎フロンターレ": "川崎F",
    "京都サンガF.C.": "京都",
    "ガンバ大阪": "G大阪",
    # 履歴CSVは「東京Ｖ」（NFKCで「東京V」）。未登録だと毎回統計確率なし・答え合わせ12/13になっていた（2026-10-17）
    "東京ヴェルディ": "東京V",
}

# fetch_toto_round の予測対象（mini/goal3 は toto の部分集合とは限らないため和集合を取る）

BATCH_PROMPT_TEMPLATE = """あなたはサッカーの予想に詳しいアナリストです。
これは予測精度を比較するシミュレーションです。実際の購入を勧めないでください。

MATCH_DATA_JSONに含まれる全試合を、各1回ずつ「ホーム勝(H) / 引分(D) /
アウェイ勝(A)」の3択で予想してください。統計確率と直近フォームは参考材料であり、
そのままコピーする答えではありません。

{pick_guidance}

HISTORICAL_MODEL_FEEDBACKは、対象回より前に確定したGemini自身の予測だけの集計です。
サンプル数を確認し、直近の外れへ過剰反応しないでください。

回答は説明文やMarkdownを付けず、次の形のJSONだけにしてください。
{{"predictions":[{{"match_key":"入力と完全一致","pick":"H|D|A",
"confidence":"高|中|低","reasoning":"日本語で簡潔に理由"}}]}}

MATCH_DATA_JSON:
{matches_json}

HISTORICAL_MODEL_FEEDBACK:
{feedback_json}
"""

STATS_CONTEXT = """【参考データ（統計モデルによる推定）】
- 勝敗確率の推定: ホーム勝 {ph:.0%} / 引分 {pd:.0%} / アウェイ勝 {pa:.0%}
- {home} 直近フォーム: {home_form}
- {away} 直近フォーム: {away_form}
- Elo（ホーム補正前）: {home_elo:.0f} vs {away_elo:.0f}
- 対戦前の直接対戦（最大5試合）: ホーム側{h2h_home}勝 / 引分{h2h_draw} / アウェイ側{h2h_away}勝
（Poisson・Elo・直接対戦を合成した独立統計。鵜呑みにせず参考程度に）
"""

VOTE_CONTEXT = """【公式toto投票率（独立した市場ベースライン）】
- ホーム勝 {ph:.1%} / 引分 {pd:.1%} / アウェイ勝 {pa:.1%}
（人気の分布であって正解確率とは限らない。統計モデルとは別情報として扱う）
"""

NO_STATS_CONTEXT = """【参考データ】
- このカードはJリーグの蓄積データが無い対戦（代表戦・カップ戦・海外等）。
  一般的なチーム力の知識をもとに推論してください。
"""


# ---------- Jリーグ統計の材料づくり ----------

def load_stats_model():
    """predict_stats.StatsModel を Jリーグ履歴で学習して返す。失敗時 None。"""
    try:
        sys.path.insert(0, ROOT)
        from predict_stats import StatsModel
        df = pd.read_csv(MATCHES_CSV, dtype={"date": str})
        df = df[df["result"].isin(["H", "D", "A"])].copy()
        model = StatsModel().fit(df)
        teams = sorted(set(df["home"]) | set(df["away"]))
        return model, teams, df
    except Exception as e:
        print(f"  [WARN] 統計モデル準備に失敗（Gemini単独で続行）: {e}")
        return None, [], None


def normalize_team(toto_name, jleague_teams):
    """toto表記のチーム名を Jリーグ履歴の表記に対応づける。無ければ None。
    Unicode幅の統一 → 明示エイリアス → 完全一致 → 双方向の部分一致。"""
    if not toto_name or not jleague_teams:
        return None

    normalized_name = unicodedata.normalize("NFKC", str(toto_name)).strip()
    normalized_teams = {
        unicodedata.normalize("NFKC", str(team)).strip(): team
        for team in jleague_teams
    }

    alias = TEAM_ALIASES.get(normalized_name)
    if alias and alias in normalized_teams:
        return normalized_teams[alias]
    if normalized_name in normalized_teams:
        return normalized_teams[normalized_name]
    cands = [
        original
        for normalized, original in normalized_teams.items()
        if normalized_name in normalized or normalized in normalized_name
    ]
    if len(cands) == 1:
        return cands[0]
    return None


def recent_form(df, team, before_date, n=5):
    """予測日より前の直近n試合だけから W/D/L を返す（新しい順）。"""
    rows = df[
        ((df["home"] == team) | (df["away"] == team))
        & (df["date"].astype(str) < str(before_date))
    ].sort_values(
        ["date", "kickoff"]).tail(n)
    out = []
    for _, r in rows.iterrows():
        if r["result"] == "D":
            out.append("分")
        elif (r["home"] == team and r["result"] == "H") or \
             (r["away"] == team and r["result"] == "A"):
            out.append("勝")
        else:
            out.append("負")
    return "".join(reversed(out)) if out else "データ無し"


def build_context(match, stats):
    """1試合分のプロンプト context（統計材料）を返す。stats=(model,teams,df) or None。"""
    if not stats or stats[0] is None:
        return NO_STATS_CONTEXT, None
    model, teams, df = stats
    h = normalize_team(match["home"], teams)
    a = normalize_team(match["away"], teams)
    if not h or not a:
        return NO_STATS_CONTEXT, None
    target_date = match.get("date") or "9999-99-99"
    pr = model.predict(h, a, target_date)
    ctx = STATS_CONTEXT.format(
        ph=pr["p_H"], pd=pr["p_D"], pa=pr["p_A"],
        home=match["home"], away=match["away"],
        home_form=recent_form(df, h, target_date),
        away_form=recent_form(df, a, target_date),
        home_elo=pr["elo_home"], away_elo=pr["elo_away"],
        h2h_home=pr["h2h"]["home_wins"], h2h_draw=pr["h2h"]["draws"],
        h2h_away=pr["h2h"]["away_wins"],
    )
    vote = match.get("vote_rates") if isinstance(match.get("vote_rates"), dict) else None
    if vote and all(vote.get(key) is not None for key in ("p_H", "p_D", "p_A")):
        ctx += VOTE_CONTEXT.format(
            ph=float(vote["p_H"]), pd=float(vote["p_D"]), pa=float(vote["p_A"])
        )
    stat_out = {
        "p_H": round(pr["p_H"], 4),
        "p_D": round(pr["p_D"], 4),
        "p_A": round(pr["p_A"], 4),
        "pick": pr["pick"],
        "method": pr["method"],
        "elo_home": round(pr["elo_home"], 1),
        "elo_away": round(pr["elo_away"], 1),
        "h2h": pr["h2h"],
        "vote_rates": vote,
    }
    return ctx, stat_out


# ---------- Gemini応答のパース ----------

def parse_batch_response(text):
    """GeminiのJSON応答を読み、predictions配列を返す。"""
    cleaned = str(text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE)
    candidates = [cleaned]
    first, last = cleaned.find("{"), cleaned.rfind("}")
    if first >= 0 and last > first:
        candidates.append(cleaned[first:last + 1])
    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        predictions = payload.get("predictions") if isinstance(payload, dict) else None
        if isinstance(predictions, list):
            return predictions
    raise ValueError("Geminiの一括JSON応答にpredictions配列がありません")


def validate_batch_predictions(raw_predictions, expected):
    """全試合が重複なくH/D/Aで返ったことを検証する。"""
    output = {}
    for item in raw_predictions:
        if not isinstance(item, dict):
            raise ValueError("Geminiの一括予測にobject以外が含まれています")
        key = str(item.get("match_key") or "")
        if key not in expected:
            raise ValueError(f"Geminiが不明な試合を返しました: {key}")
        if key in output:
            raise ValueError(f"Geminiが同じ試合を重複して返しました: {key}")
        pick = str(item.get("pick") or "").upper()
        if pick not in {"H", "D", "A"}:
            raise ValueError(f"{key}: Geminiの予測がH/D/Aではありません")
        confidence = str(item.get("confidence") or "")
        if confidence not in {"高", "中", "低"}:
            confidence = "中"
        output[key] = {
            "pick": pick,
            "confidence": confidence,
            "reasoning": str(item.get("reasoning") or "").strip()[:2000],
        }
    missing = set(expected) - set(output)
    if missing:
        raise ValueError(f"Geminiの一括予測に不足があります: {sorted(missing)}")
    return output


# ---------- 予測本体 ----------

def collect_unique_matches(round_data):
    """回号データから全ユニーク試合を (date,home,away) キーで和集合。"""
    seen = {}
    for k in KUJI_ORDER:
        sec = round_data["kuji"].get(k)
        if not sec:
            continue
        for m in sec.get("matches", []):
            key = (m.get("date"), m.get("home"), m.get("away"))
            if key not in seen:
                seen[key] = {
                    "date": m.get("date"),
                    "kickoff": m.get("kickoff"),
                    "home": m.get("home"),
                    "away": m.get("away"),
                    "vote_rates": m.get("vote_rates"),
                }
    # 日付→KO順に整列
    return sorted(seen.values(), key=lambda x: (x["date"] or "", x["kickoff"] or ""))


def predict_round(round_data, stats, model_obj, dry_run=False, existing_preds=None, feedback=None):
    """回号内の未予測試合を1回のAPI呼び出しでまとめて予測する。"""
    matches = collect_unique_matches(round_data)
    print(f"  対象 {len(matches)} 試合（toto/mini/goal3 和集合）")
    existing = {
        match_key(p): p
        for p in (existing_preds or [])
        if p.get("pick") in {"H", "D", "A"}
    }

    prepared = []
    for match in matches:
        context, stat_out = build_context(match, stats)
        prepared.append({
            **match,
            "match_key": match_key(match),
            "stats": stat_out,
            "context": context,
        })
    pending = [item for item in prepared if item["match_key"] not in existing]
    prompt_matches = [
        {
            "match_key": item["match_key"],
            "date": item.get("date"),
            "kickoff": item.get("kickoff"),
            "home": item.get("home"),
            "away": item.get("away"),
            "stats_model": item.get("stats"),
            "reference_context": item.get("context"),
        }
        for item in pending
    ]
    prompt = BATCH_PROMPT_TEMPLATE.format(
        pick_guidance=PICK_GUIDANCE,
        matches_json=json.dumps(prompt_matches, ensure_ascii=False, separators=(",", ":")),
        feedback_json=json.dumps(feedback or {}, ensure_ascii=False, separators=(",", ":")),
    )

    if dry_run:
        print(f"  DRY-RUN: 一括API呼び出し1回 / 入力 {len(pending)}試合")
        print(prompt)
        batch = {}
    elif not pending:
        print("  全試合の部分結果があるためAPI呼び出しは不要です")
        batch = {}
    else:
        try:
            started = time.time()
            response = model_obj.generate_content(prompt)
            raw_predictions = parse_batch_response(response.text)
            expected = {item["match_key"]: item for item in pending}
            batch = validate_batch_predictions(raw_predictions, expected)
            print(f"  一括予測成功: {len(batch)}試合 / API 1回 / {time.time()-started:.1f}秒")
        except Exception as error:
            print(f"  [ERR] 一括予測失敗: {type(error).__name__}: {error}")
            batch = {}

    predictions = []
    for item in prepared:
        key = item["match_key"]
        base = {field: item.get(field) for field in ("date", "home", "away", "kickoff")}
        if key in existing:
            prediction = {**existing[key], **base, "stats": item.get("stats")}
            print(f"  {item['home']} vs {item['away']}: {prediction['pick']} (部分結果を再利用)")
        elif key in batch:
            prediction = {**base, **batch[key], "stats": item.get("stats")}
            print(f"  {item['home']} vs {item['away']}: {prediction['pick']} "
                  f"(自信 {prediction['confidence']})")
        else:
            prediction = {**base, "pick": "", "confidence": "",
                          "reasoning": "(dry-run)" if dry_run else "",
                          "stats": item.get("stats")}
        predictions.append(prediction)
    return predictions


def save(round_no, preds, today, partial=False, feedback_count=0):
    suffix = ".partial" if partial else ""
    path = os.path.join(DATA_DIR, f"gemini_round_{round_no}{suffix}.json")
    data = {"round": round_no, "model": MODEL_NAME,
            "strategy_version": STRATEGY_VERSION,
            "generated_date": today.isoformat(),
            "feedback_settled_count": feedback_count,
            "predictions": preds}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return path


def target_round_files(args):
    """CLI引数から対象 round_*.json のパス一覧を決める。"""
    nums = [a for a in args if a.isdigit()]
    if nums:
        return [os.path.join(DATA_DIR, f"round_{n}.json") for n in nums]
    return sorted(glob.glob(os.path.join(DATA_DIR, "round_*.json")))


def main():
    today = datetime.date.today()
    args = sys.argv[1:]
    dry_run = "--dry-run" in args

    files = target_round_files(args)
    files = [f for f in files if os.path.exists(f)]
    if not files:
        print("対象の round_*.json がありません。先に fetch_toto_round.py を実行してください。")
        return 1

    # Gemini クライアント（dry-run 時は不要）
    model_obj = None
    if not dry_run:
        api_key = get_runtime_value("GEMINI_API_KEY")
        if not api_key:
            print("[ERROR] 環境変数 GEMINI_API_KEY が未設定です。")
            print("       credentials.env に GEMINI_API_KEY=AIza... を設定し、")
            print("       バッチ経由（環境変数を展開した状態）で実行してください。")
            print("       プロンプト確認だけなら --dry-run を付けてAPI無しで実行できます。")
            return 1
        import google.generativeai as genai
        genai.configure(api_key=api_key)
        model_obj = genai.GenerativeModel(MODEL_NAME)

    stats = load_stats_model()
    print(f"=== Gemini toto予測 ({MODEL_NAME}{' / DRY-RUN' if dry_run else ''}) ===")

    failed = False
    for f in files:
        with open(f, "r", encoding="utf-8") as fp:
            round_data = json.load(fp)
        rno = round_data["round"]
        print(f"\n第{rno}回 ({os.path.basename(f)})")
        feedback = load_model_feedback(Path(DATA_DIR), int(rno), "gemini")
        print(f"  Gemini自己フィードバック: {feedback['settled_predictions']}試合")
        partial_path = os.path.join(DATA_DIR, f"gemini_round_{rno}.partial.json")
        existing_preds = []
        if not dry_run and os.path.exists(partial_path):
            try:
                with open(partial_path, "r", encoding="utf-8") as fp:
                    existing_preds = json.load(fp).get("predictions", [])
            except (OSError, json.JSONDecodeError) as e:
                print(f"  [WARN] 部分結果を読み込めません（新規予測で続行）: {e}")
        preds = predict_round(
            round_data, stats, model_obj, dry_run=dry_run,
            existing_preds=existing_preds,
            feedback=feedback,
        )
        if dry_run:
            continue
        done = sum(1 for p in preds if p["pick"])
        if done != len(preds):
            # 不完全な予測を本番ファイルにしない。次回バッチで再試行できる状態を保つ。
            path = save(
                rno, preds, today, partial=True,
                feedback_count=feedback["settled_predictions"],
            )
            print(f"  [ERROR] 予想確定 {done}/{len(preds)}。部分結果: {path}")
            failed = True
            continue
        path = save(
            rno, preds, today,
            feedback_count=feedback["settled_predictions"],
        )
        print(f"  → 保存: {path}  予想確定 {done}/{len(preds)}")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
