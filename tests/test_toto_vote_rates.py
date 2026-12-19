"""toto公式投票率の解析と回号データへの接続を確認する。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TOTO_DIR = Path(__file__).resolve().parents[1] / "toto"
sys.path.insert(0, str(TOTO_DIR))

from fetch_toto_vote_rates import attach_vote_rates, parse_vote_rates  # noqa: E402


class TotoVoteRateTest(unittest.TestCase):
    def test_parse_official_style_table(self) -> None:
        html = """
        <table>
          <tr><th>開催日</th><th>時間</th><th>試合NO</th><th>ホーム</th>
              <th>ホーム90分勝ち</th><th>その他</th><th>ホーム90分負け</th><th>アウェイ</th></tr>
          <tr><td>11/07</td><td>13:00</td><td>1</td><td>清水</td>
              <td>258,372（41.29%）</td><td>158,575（25.34%）</td>
              <td>208,868（33.37%）</td><td>東京Ｖ</td></tr>
          <tr><td>11/07</td><td>14:00</td><td>2</td><td>横浜FM</td>
              <td>73.97%</td><td>13.34%</td><td>12.69%</td><td>岡山</td></tr>
        </table>
        """
        rates = parse_vote_rates(html)
        self.assertEqual(set(rates), {"1", "2"})
        self.assertAlmostEqual(rates["1"]["p_H"], 0.4129, places=4)
        self.assertAlmostEqual(sum(rates["2"].values()), 1.0, places=5)

    def test_attach_only_updates_toto_matches(self) -> None:
        data = {
            "round": 1670,
            "kuji": {
                "toto": {"matches": [{"no": "1", "home": "清水", "away": "東京V"}]},
                "mini_a": {"matches": [{"no": "1", "home": "清水", "away": "東京V"}]},
            },
        }
        count = attach_vote_rates(
            data, {"1": {"p_H": 0.4, "p_D": 0.25, "p_A": 0.35}}
        )
        self.assertEqual(count, 1)
        self.assertEqual(data["kuji"]["toto"]["matches"][0]["vote_rates"]["p_H"], 0.4)
        self.assertNotIn("vote_rates", data["kuji"]["mini_a"]["matches"][0])


if __name__ == "__main__":
    unittest.main()
