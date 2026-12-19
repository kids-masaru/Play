# Ubuntuへの移行時に引き継ぐもの

## ローカルLLMの停止

GPUなしのデスクトップでは、定時処理の環境に `BOAT_LOCAL_LLM=off` を設定する。未設定または `on` なら従来どおり動く。

- 朝の `update_battle_dashboard.py` は学習Qwenの2系統をスキップする。Codex・Claude・Gemini・Grok・Jevと集計は通常どおり。
- `playbook_predict.py` はローカル3系統を停止する。Codex・Claudeは続行し、明示指定も警告して停止する。
- 夜の `local_ai_pipeline.py` はLightGBMの計算を続け、統合天才AIの生成・反省・それらの保存だけを停止する。
- `morning_odds_runner.py` の基本Gemmaは従来から停止済み。LightGBMによる決定論版の予測・保存は続行する。

手動実験用のOllama呼び出しは、通常の定時処理から独立している。`predict_gemma_ft.py`（単体実行時）、`predict_with_deepseek.py`（旧方式）、`backfill_battle_predictions.py`（Gemmaの過去予測）、`compare_qwen_gemma.py`、`gemma_finetune/compare_disciples_qwen.py`、`gemma_finetune/backtest_disciples.py`、`gemma_finetune/compare_teachers.py`。GPUを追加するまでこれらの手動実行は保留する。

## GitHubから取得した後のデータ移行

公開リポジトリに収録されるのはコード・LightGBMモデル・公開済み形式の予測と集計。学習用生成データ、内部履歴、設定の秘密値は別経路で移行する。

ノートPCでは `daily_data/` と `dashboard/public/daily_data/` が同一実体を参照している。移行時は同じデータ配置を再現するか、両方のパスが必要なデータを読めるようにする。Ubuntuで別ディレクトリのまま運用すると、予測・結果・心得集の保存先が分かれて履歴が欠落する場合がある。既存の公開フォルダのファイルも保全する。

GitHubの取得後に、非公開の移行経路で次を引き継ぐ。

- `daily_data/` の出走表、確定結果、直前情報、オッズ、予測、反省、CLV記録、Jevの累積判定履歴、`playbooks/` と心得集あり版の予測CSV。過去の成績・日々の学習・シャドー検証に必要。
- `past_data/` の履歴と `data/` のSQLiteデータベース。過去成績の再計算と週次LightGBM再学習に必要。
- `tmp/boat-rank-research/snapshots/` と `tmp/boat-model-trial/` の実験記録。締切前の証拠と試行の記録を維持するため必要。キャッシュや一時バイナリは再取得可能。
- `toto/data/` の回号・AI予測・答え合わせ・投票率・統計モデル等のローカル履歴。`toto/qwen_data/` と学習バッチは通常運用に不要。研究を再開する場合に別途保全する。
- サービスの設定とCLI認証はデスクトップ側で安全に設定する。秘密値はリポジトリに含めない。

Ubuntuの定時実行側ではJST（`Asia/Tokyo`）と作業ディレクトリを設定し、朝・夜・締切・totoの既存の実行順を再現する。CodexとClaudeのCLIはPATH上で認識できるようにする。移行前後の二重実行を避け、初回の公開データ・通知・確定結果・シャドー比較の更新を確認する。
