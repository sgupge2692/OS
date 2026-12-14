# RyotaOS 現状整理

最終更新: 2026-12-14  
基準コミット: `8d21211`（#20〜#23 マージ後）  
調査方法: リポジトリ、Git 状態、テスト、CI、launchd サービス、SQLite ジョブ、データディレクトリを読み取り確認

## 1. サマリ

RyotaOS は「講義動画を置くと、科目判定・音声化・文字起こし・配置まで自動で行う」状態まで到達している。
University System の中核パイプラインと常駐監視は実装済みで、テストと CI も動作している。

次のボトルネックは「処理済み講義を使った学習支援」である。
要約、Markdown ノート、進捗記録、学習計画、Anki 化はまだ実装されていない。

## 2. Git / CI

| 項目 | 状態 |
|---|---|
| main | クリーン。最新の機能 PR はマージ済み |
| 未マージ PR | 調査時点でなし |
| テスト | `pytest` 97 passed |
| Lint | `ruff check .` 成功 |
| CI | GitHub Actions（ruff + pytest）成功 |
| ブランチ運用 | Issue ごとに `feature/<issue>-<slug>` |

## 3. 実装済み

### Core

- `core/config.py`: `config/settings.json` と環境変数による設定。`DATA_ROOT`、Downloads、DB、ログ、監視間隔を外部化。
- `core/state.py`: SQLite ジョブストア。状態、出力、警告、エラー、試行回数、fingerprint 重複排除。
- `core/logging.py`: ローテーション付きファイルログ。
- `ryotaos/cli.py`: `lecture process/batch`、`jobs list/retry`、`watcher run/start/stop/status/logs`、`skills list`。

### Skills

- `skills/media/video_to_audio.py`: ffmpeg 音声化。atomic rename、ffprobe 検証、上書き保護、JSON 出力。
- `skills/university/transcribe.py`: mlx-whisper 文字起こし。日本語、時刻付き TXT、空結果失敗、atomic rename、上書き保護。
- `skills/university/course_generator.py`: 科目フォルダ生成、`courses.json` 登録、`filename_patterns`、曖昧判定、NFKC 正規化。

### Services

- `services/lecture_pipeline.py`: 科目判定 → 音声化 → 文字起こし → 原動画移動 → ジョブ記録。失敗時は原本を保持。
- `services/downloads_watcher.py`: Downloads のポーリング監視。安定判定（10秒×3回 + 30秒静止）、一時ファイル除外、未分類の保留、再警告抑制。
- `services/downloads_watcher/service.sh`: launchd 登録。Python watcher を起動。

### データ / 設定

- `config/courses.json`: 科目名と判定パターン。現在はマルチメディア情報処理とオペレーティングシステムを登録。
- `config/settings.example.json`: 設定例。`config/settings.json` は Git 管理外。
- `data/jobs.db`: 講義処理ジョブ。`data/university/<slug>/{lectures,audio,transcripts,notes,assignments,anki,exams}`。
- `data/`、`logs/*.log`、`.venv/`、`config/settings.json` は Git 管理外。

### テスト

- 単体: 科目判定、音声化、文字起こし、設定、状態、Pipeline、Watcher、CLI
- 実 ffmpeg を使ったスモーク確認済み（一時ディレクトリ）
- 実講義データを使ったテスト fixture は持たない（個人情報保護）

## 4. 部分実装

| 項目 | 現状 | 不足 |
|---|---|---|
| 科目管理 | `courses.json` の手動登録とパターン | GUI/CLI からの一覧・編集、シラバス連携 |
| 講義処理 | 音声化と文字起こしまで | 要約、ノート、復習、Anki への接続 |
| ジョブ | 状態と出力を記録 | 自動リトライ、失敗通知、同時実行制御 |
| 監視 | ポーリングで安定判定 | fswatch イベント、停止/再開の CLI 状態表示 |
| Skill 呼び出し | 各スクリプトが独立 | 共通メタデータ、Registry、Agent からの発見 |
| ログ | ファイル出力 | 構造化ログ、個人情報マスキング、ジョブ相関 ID |

## 5. 未実装

### University

- 講義要約
- Markdown ノート生成
- Anki カード生成
- 試験問題生成
- 試験範囲・試験日管理
- 学習時間・進捗記録
- 試験日からの逆算計画
- 今日の学習ページ提案
- 未完了タスク繰越
- 復習スケジュール
- 苦手分野分析
- GPA・単位数管理
- レポート進捗
- シラバス解析、Moodle 連携

### その他

- Planning System（TODO、日次/週次/月次レビュー、習慣、ポモドーロ）
- Fitness System
- Career System
- Knowledge Management（PDF/記事/YouTube 要約、Obsidian、検索）
- Main Agent（自然言語ルーティング、タスク分解、承認フロー）
- Coding Agent（Issue から PR）
- GUI、Docker、配布

## 6. 運用状況（調査時点）

- launchd サービス `com.ryotaos.downloads-watcher` は稼働中。
- Downloads の OS 講義動画 25 本が `operating_system` として分類され、順次処理中。
- 調査時点で 4 本が `DONE`（音声・文字起こし・原動画移動まで完了）。
- 科目判定できない 2 本は `NEEDS_REVIEW` として原本を Downloads に保持。
- 既存の講義音声・文字起こしの削除・上書きは行っていない。

処理は 1 本ずつ順番に行われ、文字起こしには講義長に応じた時間がかかる。
正確な進捗は `python -m ryotaos jobs list` とログで確認する。

## 7. 既知の制約・リスク

1. 文字起こし品質は音声・モデルに依存する。固有名詞の誤認識があり得る。
2. 要約・問題生成に外部 LLM を使う場合、費用・プライバシー・再現性の課題がある。初期実装はローカル決定論を優先する。
3. Watcher はポーリング方式。イベント即時性は fswatch より劣る。
4. 完了判定はヒューリスティック。処理前の ffprobe 検証で補う。
5. ジョブの自動リトライと同時実行制御は未実装。
6. `courses.json` の `Tp` パターンは設定依存。別科目の可能性がある場合は見直しが必要。
7. Skill の共通インターフェースがなく、Agent から安全に呼び出す統一手段がない。
8. 学習データのスキーマ・保存期間・バックアップ方針は未決定。

## 8. 更新ルール

- 機能 PR が main にマージされたら、この文書の「実装済み / 未実装」を更新する。
- 個人情報、絶対パス、実講義ファイル名、文字起こし本文を記載しない。
- 日付と基準コミットを更新する。
