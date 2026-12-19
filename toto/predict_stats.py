"""統計モデルによる 1X2(ホーム勝/引分/アウェイ勝) 予測。

手法: 簡易ポアソンモデル（Dixon-Coles 系の軽量版）
  - 各チームの「攻撃力 attack」「守備力 defense」を直近N試合から算出
    attack  = そのチームの1試合平均得点 / リーグ平均
    defense = そのチームの1試合平均失点 / リーグ平均
  - 予測の期待得点:
    λ_home = リーグ平均得点 × attack[home] × defense[away] × ホーム補正
    λ_away = リーグ平均得点 × attack[away] × defense[home] / ホーム補正
  - 両者をポアソン分布として全スコアの確率を合計 → P(H), P(D), P(A)
  - リーク防止: 各試合の予測には「その試合より前」の試合だけを使う

CLI:
  python toto/predict_stats.py --backtest        # 2025年で的中率を検証
"""
import os
import sys
import io
import bisect
from math import exp, factorial
import pandas as pd

try:
    sys.stdout.reconfigure(encoding="utf-8")  # 冪等。import 経由でも stdout を壊さない
except Exception:
    pass

ROOT = os.path.dirname(os.path.abspath(__file__))
MATCHES_CSV = os.path.join(ROOT, "data", "jleague_matches.csv")

LOOKBACK = 30      # 直近何試合で強さを測るか
MIN_GAMES = 5      # これ未満は平均的チーム(attack=defense=1)扱い
HOME_BOOST = 1.10  # ホーム補正(経験的)
MAX_GOALS = 8      # ポアソン合計の打ち切り
ELO_K = 20.0
ELO_HOME_ADVANTAGE = 65.0
ELO_WEIGHT = 0.25
H2H_WEIGHT = 0.10
H2H_LOOKBACK = 5


def poisson_pmf(k, lam):
    return exp(-lam) * lam ** k / factorial(k)


def match_probs(lam_h, lam_a, maxg=MAX_GOALS):
    """期待得点(λ)から P(H), P(D), P(A) を返す。"""
    ph = [poisson_pmf(i, lam_h) for i in range(maxg + 1)]
    pa = [poisson_pmf(j, lam_a) for j in range(maxg + 1)]
    pH = pD = pA = 0.0
    for i in range(maxg + 1):
        for j in range(maxg + 1):
            p = ph[i] * pa[j]
            if i > j:
                pH += p
            elif i == j:
                pD += p
            else:
                pA += p
    s = pH + pD + pA
    return pH / s, pD / s, pA / s


class StatsModel:
    """直近フォーム・Elo・直接対戦から、時系列を守って1X2確率を出す。"""

    def __init__(
        self,
        lookback=LOOKBACK,
        min_games=MIN_GAMES,
        home_boost=HOME_BOOST,
        use_elo=True,
        use_h2h=True,
    ):
        self.lookback = lookback
        self.min_games = min_games
        self.home_boost = home_boost
        self.use_elo = use_elo
        self.use_h2h = use_h2h
        # team -> ソート済み [(date, gf, ga), ...]
        self._hist = {}
        self._dates = {}
        # 未来情報を混ぜずリーグ平均を引くための試合日・累積得点。
        self._league_dates = []
        self._league_goal_prefix = [0.0]
        # team -> [(date, match後Elo), ...]
        self._elo_hist = {}
        self._elo_dates = {}
        # 直接対戦は予測日より前だけを最大5試合使う。
        self._h2h_hist = {}
        self._h2h_dates = {}

    def fit(self, df):
        """履歴をチームごとに時系列で蓄積。df は結果確定済みのみ使用。"""
        d = df[df["result"].isin(["H", "D", "A"])].copy()
        d = d.sort_values(["date", "kickoff"], na_position="last")
        ratings = {}
        for _, r in d.iterrows():
            date = str(r["date"])
            home = str(r["home"])
            away = str(r["away"])
            hg, ag = float(r["home_goals"]), float(r["away_goals"])
            self._hist.setdefault(home, []).append((date, hg, ag))
            self._hist.setdefault(away, []).append((date, ag, hg))
            self._league_dates.append(date)
            self._league_goal_prefix.append(self._league_goal_prefix[-1] + hg + ag)
            pair_key = tuple(sorted((home, away)))
            self._h2h_hist.setdefault(pair_key, []).append((date, home, away, hg, ag))

            home_rating = ratings.get(home, 1500.0)
            away_rating = ratings.get(away, 1500.0)
            expected_home = 1.0 / (
                1.0 + 10.0 ** (-(home_rating + ELO_HOME_ADVANTAGE - away_rating) / 400.0)
            )
            actual_home = 1.0 if hg > ag else 0.5 if hg == ag else 0.0
            change = ELO_K * (actual_home - expected_home)
            ratings[home] = home_rating + change
            ratings[away] = away_rating - change
            self._elo_hist.setdefault(home, []).append((date, ratings[home]))
            self._elo_hist.setdefault(away, []).append((date, ratings[away]))

        # 各チームの日付列(二分探索用)
        self._dates = {t: [x[0] for x in v] for t, v in self._hist.items()}
        self._elo_dates = {t: [x[0] for x in v] for t, v in self._elo_hist.items()}
        self._h2h_dates = {
            pair: [item[0] for item in history]
            for pair, history in self._h2h_hist.items()
        }
        return self

    def _league_average(self, before_date):
        """予測日より前のリーグ平均得点。未来の得点は使わない。"""
        idx = bisect.bisect_left(self._league_dates, before_date)
        if idx <= 0:
            return 1.3
        return self._league_goal_prefix[idx] / (2.0 * idx)

    def _strength(self, team, before_date):
        """before_date より前の直近N試合から (attack, defense) を返す。"""
        hist = self._hist.get(team)
        if not hist:
            return 1.0, 1.0
        idx = bisect.bisect_left(self._dates[team], before_date)
        window = hist[max(0, idx - self.lookback):idx]
        if len(window) < self.min_games:
            return 1.0, 1.0
        gf = sum(w[1] for w in window) / len(window)
        ga = sum(w[2] for w in window) / len(window)
        league_avg = self._league_average(before_date)
        attack = gf / league_avg if league_avg else 1.0
        defense = ga / league_avg if league_avg else 1.0
        return attack, defense

    def _elo_before(self, team, before_date):
        history = self._elo_hist.get(team, [])
        if not history:
            return 1500.0
        idx = bisect.bisect_left(self._elo_dates[team], before_date)
        return history[idx - 1][1] if idx > 0 else 1500.0

    def _h2h_before(self, home, away, before_date):
        """現在のホーム側から見た過去直接対戦の勝分敗を返す。"""
        pair_key = tuple(sorted((home, away)))
        history = self._h2h_hist.get(pair_key, [])
        idx = bisect.bisect_left(self._h2h_dates.get(pair_key, []), before_date)
        found = []
        for date, old_home, old_away, hg, ag in history[max(0, idx - H2H_LOOKBACK):idx]:
            if hg == ag:
                outcome = "D"
            elif (old_home == home and hg > ag) or (old_away == home and ag > hg):
                outcome = "H"
            else:
                outcome = "A"
            found.append(outcome)
        recent = found[-H2H_LOOKBACK:]
        return {
            "games": len(recent),
            "home_wins": recent.count("H"),
            "draws": recent.count("D"),
            "away_wins": recent.count("A"),
        }

    def predict(self, home, away, date):
        """1試合の (P_H, P_D, P_A) と予想(H/D/A)を返す。"""
        a_h, d_h = self._strength(home, date)
        a_a, d_a = self._strength(away, date)
        league_avg = self._league_average(date)
        lam_h = league_avg * a_h * d_a * self.home_boost
        lam_a = league_avg * a_a * d_h / self.home_boost
        base_h, pD, base_a = match_probs(lam_h, lam_a)

        elo_home = self._elo_before(home, date)
        elo_away = self._elo_before(away, date)
        elo_expectancy = 1.0 / (
            1.0 + 10.0 ** (-(elo_home + ELO_HOME_ADVANTAGE - elo_away) / 400.0)
        )
        h2h = self._h2h_before(home, away, date)

        non_draw = base_h + base_a
        poisson_share = base_h / non_draw if non_draw else 0.5
        elo_weight = ELO_WEIGHT if self.use_elo else 0.0
        h2h_weight = (
            H2H_WEIGHT * min(1.0, h2h["games"] / H2H_LOOKBACK)
            if self.use_h2h and h2h["games"] >= 3
            else 0.0
        )
        h2h_share = (
            (h2h["home_wins"] + 0.5 * h2h["draws"]) / h2h["games"]
            if h2h["games"]
            else 0.5
        )
        form_weight = max(0.0, 1.0 - elo_weight - h2h_weight)
        home_share = (
            form_weight * poisson_share
            + elo_weight * elo_expectancy
            + h2h_weight * h2h_share
        )
        pH = non_draw * home_share
        pA = non_draw * (1.0 - home_share)
        pick = max((("H", pH), ("D", pD), ("A", pA)), key=lambda x: x[1])[0]
        return {
            "p_H": pH,
            "p_D": pD,
            "p_A": pA,
            "pick": pick,
            "lam_h": lam_h,
            "lam_a": lam_a,
            "league_avg_before": league_avg,
            "elo_home": elo_home,
            "elo_away": elo_away,
            "elo_expectancy": elo_expectancy,
            "h2h": h2h,
            "method": "poisson_elo_h2h_v2" if (self.use_elo or self.use_h2h) else "poisson_form_v1",
        }


def backtest(test_year=2025):
    """フォーム単体とElo/H2H版を、同じ未未来情報条件で比較する。"""
    df = pd.read_csv(MATCHES_CSV, dtype={"date": str})
    df = df[df["result"].isin(["H", "D", "A"])].copy()

    models = {
        "フォームPoisson": StatsModel(use_elo=False, use_h2h=False).fit(df),
        "Poisson+Elo+直接対戦": StatsModel().fit(df),
    }

    test = df[df["season"].astype(str) == str(test_year)].copy()
    test = test.sort_values(["date", "kickoff"])

    n = 0
    base_hit = 0  # ベースライン: 常にホーム(H)
    import math
    scores = {name: {"hit": 0, "logloss": 0.0, "brier": 0.0} for name in models}
    for _, r in test.iterrows():
        actual = r["result"]
        n += 1
        if actual == "H":
            base_hit += 1
        for name, model in models.items():
            pr = model.predict(r["home"], r["away"], r["date"])
            probabilities = {"H": pr["p_H"], "D": pr["p_D"], "A": pr["p_A"]}
            scores[name]["hit"] += int(pr["pick"] == actual)
            scores[name]["logloss"] += -math.log(max(probabilities[actual], 1e-9))
            scores[name]["brier"] += sum(
                (probability - float(choice == actual)) ** 2
                for choice, probability in probabilities.items()
            )

    print(f"=== バックテスト {test_year} ===")
    print(f"対象試合: {n}")
    if not n:
        return
    print(f"ベースライン(常にホーム) 的中率: {base_hit/n*100:.1f}%")
    for name, score in scores.items():
        print(
            f"{name}: 的中率 {score['hit']/n*100:.1f}% ({score['hit']}/{n}) / "
            f"log loss {score['logloss']/n:.3f} / Brier {score['brier']/n:.3f}"
        )


if __name__ == "__main__":
    if "--backtest" in sys.argv:
        backtest()
    else:
        print("使い方: python toto/predict_stats.py --backtest")
