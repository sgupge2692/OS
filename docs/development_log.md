# RyotaOS 開発履歴

最終更新: 2026-12-21

この文書は、Issue ごとの変更・テスト・PR・マージ・運用影響を記録する。
個人情報、絶対パス、実際の講義ファイル名は記載しない。

## 運用ルール

- main への直接コミットはしない。
- Issue → Branch → Implementation → Test → Review → PR → CI → Squash Merge。
- 自動マージは品質ゲートをすべて満たす場合のみ。
- 既存データの削除、破壊的 DB 変更、認証情報の変更、機密情報の外部送信は承認必須。
- 高リスク操作は実行せず、Issue に記録して停止する。

## 2026-12-14

### #24 現状整理と開発計画

- 変更: `docs/current_status.md`, `docs/development_plan.md`
- テスト: ruff 成功、pytest 97 passed
- PR: #25
- マージ: Squash `d4306df`
- 運用影響: なし

### #26 Skill 共通インターフェース + Registry

- 変更: `core/skill.py`, `core/registry.py`, `skills/registry.py`, `ryotaos skills specs`
- テスト: ruff 成功、pytest 108 passed。登録・重複・例外・実行時間・CLI を検証
- PR: #32
- マージ: Squash `6a880b5`
- 運用影響: なし。既存 Skill は未変更

### #27 Lecture Summarizer

- 変更: `skills/university/summarize.py`。時刻付き文字起こしから要約 MD/JSON を生成
- 方式: ローカル抽出。外部 API 不使用
- テスト: ruff 成功、pytest 121 passed（main 取り込み後）
- PR: #33
- マージ: Squash `24eae67`
- 運用影響: なし。実データは読み取りのみ

### #28 Markdown Note Generator

- 変更: `skills/university/note_generator.py`。要約と文字起こしから科目ノートを生成
- テスト: ruff 成功、pytest 134 passed
- PR: #34
- マージ: Squash `7702f81`
- 運用影響: なし。実データは読み取りのみ

### #29 Learning Progress Tracker

- 変更: `core/study.py`, `ryotaos/study_cli.py`, `skills/university/study.py`, `skills/registry.py`
- DB: `data/study.db` を新設。`jobs.db` とは分離し、`user_version` 1 で管理
- 機能: 学習記録、科目別集計、タスク追加/完了/繰越、試験日/範囲の登録
- テスト: ruff 成功、pytest 149 passed
- 統合スモーク: 記録→集計→繰越→完了→試験登録。integrity ok、`jobs.db` 未作成
- PR: #39
- マージ: Squash `5c846d0`
- main 検証: ruff 成功、pytest 149 passed
- 運用影響: なし。Watcher / 講義ジョブは再起動不要

### #30 Study Planner

- 変更: `core/study_plan.py`, `skills/university/study_planner.py`, `core/study.py`, `ryotaos/study_cli.py`
- 機能: 試験日から逆算した日別ページ、復習日、今日のタスク、未達ページ、再計画履歴
- DB: `study_plans` を追加。`tasks` に `plan_id` / `plan_date`。v1→v2 は列追加のみ
- テスト: ruff 成功、pytest 169 passed
- 統合スモーク: 作成→今日のタスク→再計画→履歴。integrity ok、user_version 2、`jobs.db` 未作成
- PR: #42
- マージ: Squash `7e84080`
- main 検証: ruff 成功、pytest 169 passed
- 運用影響: なし。Watcher / 講義ジョブは再起動不要


### #31 Anki Generator

- 変更: `skills/university/anki_generator.py`, `skills/registry.py`
- 機能: 要約 JSON / Markdown ノートから Q/A・cloze 候補を TSV 出力
- 出力: `Front<TAB>Back<TAB>Tags<TAB>Reference`。元ファイルとタイムスタンプを保持
- テスト: ruff 成功、pytest 178 passed
- 統合スモーク: Q/A 2 件 / both 4 件。元要約の SHA-256 不変
- PR: #44
- マージ: Squash `cac414e`
- main 検証: ruff 成功、pytest 178 passed
- 運用影響: なし。Anki への自動書き込みなし


### #46 Study Analytics（学習分析・週次レビュー）

- 変更: `core/study_analytics.py`, `skills/university/study_analytics.py`, `ryotaos/study_cli.py`, `skills/registry.py`
- 機能: 期間別の学習量、科目別、学習日数、連続学習日数、タスクの期限切れ/今日/今後7日、試験と計画不足、推奨アクション
- DB: `study.db` の読み取りのみ。スキーマ変更なし
- 出力: `study analytics`（`--days`, `--course`, `--today`, `--json`）、`university.analytics` Skill
- テスト: ruff 成功、pytest 187 passed
- 統合スモーク: 2 セッション / 75 分 / 6 ページ、期限切れ 1 件、試験 6 日後・不足 12 ページを表示。`jobs.db` 未作成、integrity ok、user_version 2
- PR: #47
- マージ: Squash `ccb6d9b`
- main 検証: ruff 成功、pytest 187 passed。`skills specs` が `university.analytics` を含む 6 Skill を返す
- 運用影響: なし。読み取り専用のため Watcher / 講義ジョブは再起動不要
- 注意: 意味理解に基づく苦手判定は行わない。記録不足は警告として表示する


### #49 Planning System（日次・週次計画・レビュー）

- 変更: `core/planning.py`, `ryotaos/planning_cli.py`, `skills/university/planning.py`, `core/study.py`, `ryotaos/cli.py`, `skills/registry.py`
- 機能: 今日/今後7日の TODO、優先度・見積時間、日ごとの学習可能時間、繰越、日次/週次レビュー、明日の候補、推奨アクション
- 繰越: 翌日以降へ最大 3 件/日・合計 10 件。移動履歴を `task_moves` に保存。計画タスクは `study plan replan` に委譲
- DB: `study.db` を v2→v3 へ列・テーブル追加のみで移行（`tasks.priority` / `tasks.estimated_minutes` / `planning_capacity` / `planning_reviews` / `task_moves`）
- 出力: `planning today/week/task/capacity/carry/review`、`university.planning` Skill
- テスト: ruff 成功、pytest 207 passed
- 統合スモーク: v3 migration / integrity ok、`planning today/week/carry/review` と `study analytics` の併用、`jobs.db` 未作成
- PR: #50
- マージ: Squash `5098ea9`
- main 検証: ruff 成功、pytest 207 passed
- 運用影響: なし。読み取り・追記のみのため Watcher / 講義ジョブは再起動不要
- 注意: 優先度・見積時間が未設定の既存タスクは `normal` / 未設定として扱う。繰越上限を超える期限切れタスクは警告として残る

### #52 Fitness System（記録と漸進的負荷）

- 変更: `core/fitness.py`, `ryotaos/fitness_cli.py`, `skills/health/fitness.py`, `ryotaos/cli.py`, `skills/registry.py`
- 機能: 種目マスタ、ワークアウト記録（区分・セット・重量・回数・RPE・ウォームアップ）、体重・体脂肪率、睡眠・疲労、期間別サマリ、体重変化、漸進的負荷の目安
- 漸進的負荷: 前回 8 回以上 → 上半身 +2.5kg / 脚 +5kg、8 回未満 → 同じ重量で回数 +1、自重 → 回数 +1、RPE 9 以上 → 据え置き
- 安全: 高 RPE・疲労度 8 以上・連続 6 日以上で休養を促す警告。断定・医療的助言はしない
- DB: `data/fitness.db` を新設（`jobs.db` / `study.db` と分離、`user_version` 1）。追記のみ
- 出力: `fitness exercise/log/sets/body/wellness/status/suggest`、`health.fitness` Skill
- テスト: ruff 成功、pytest 220 passed
- 統合スモーク: 種目追加→セット記録→身体・体調記録→status→suggest。`fitness.db` の `user_version` 1 / integrity ok、`jobs.db` / `study.db` 未作成、`skills specs` が `health.fitness` を返す
- PR: #53
- マージ: Squash `fb851e5`
- main 検証: ruff 成功、pytest 220 passed
- 運用影響: なし。読み取り・追記のみのため Watcher / 講義ジョブは再起動不要
- 注意: カロリー・タンパク質、増減量計画、BIG3 推定、停滞分析、グラフは未実装

## 2026-12-15

### #79 読み取り専用ダッシュボード

- 変更: `core/gui_data.py`, `core/study.py`, `services/gui_server.py`, `services/downloads_watcher.py`, `README.md`, tests
- GUI: `/` に今日のTODO、学習計画と進捗、Study Analytics、Fitness、Career、講義ジョブ、Watcher状態、version を追加
- 再利用: `core.planning.build_agenda` / `core.study_analytics.analyze` / `StudyStore(readonly=True)`
- 安全: SQLite `mode=ro` + `query_only`、DB未作成時に非作成、jobs.dbのsourceはbasenameのみ、loopback/Host制限を維持
- Watcher: macOS launchd の state/pid/last exit を読み取り。非macOS/Dockerは「確認対象外」
- テスト: ruff 成功、pytest 297 passed（+5）。DBハッシュ不変、readonly書き込み拒否、Watcher解析を追加
- Docker: test image 297 passed、compose GUI の8セクション/version表示と `/healthz` を確認
- PR: #80
- マージ: Squash `63d187e`
- 運用影響: なし。認証方式・DBスキーマは変更せず、読み取り専用を維持

### #81 Approval-first GUI Write 設計

- 変更: `docs/approval_first_gui_write.md`, `docs/current_status.md`, `docs/development_plan.md`
- 設計: 入力 → プレビュー → 承認 → 実行 → 結果確認、操作状態 machine、allowlist、監査ログ
- リスク: Low/Medium/High を定義。認証変更・外部公開・破壊的データ操作・初回リリース公開はユーザー承認必須
- セキュリティ: CSRF、Origin/Referer、Host制限、loopback限定、承認トークン一度限り、二重実行防止
- テスト方針: 状態遷移、TTL/再利用、CSRF、ロールバック、二重実行、UI導線
- PR: #82
- 運用影響: 設計のみ。書き込み・認証・DB変更は行わない

### #76 リリースバージョニングと GHCR 公開フロー

- 変更: `core/version.py`, `ryotaos/__init__.py`, `ryotaos/cli.py`, `Dockerfile`, `.github/workflows/release.yml`, `.github/workflows/ci.yml`, `README.md`, `tests/test_release.py`
- バージョン: `core/version.py` の `__version__`（0.1.0）を唯一の源にし、`pyproject.toml` と Dockerfile の既定値をテストで同期
- CLI: `ryotaos --version` / `python -m ryotaos --version` を追加
- Docker: runtime / test に OCI ラベル（title / description / version）を付与。test ステージでリリース設定テストも実行
- リリース: `v*` タグ時のみ version 検証 → test イメージ実行 → GHCR へ runtime を push。安定版のみ `latest`
- CI: runtime の `--version` と OCI ラベルを検証。compose 設定と非 root 検証は継続
- テスト: ruff 成功、pytest 292 passed（+3）。Docker test image 内でも 292 passed
- 検証: runtime `--version` = `ryotaos 0.1.0`、OCI label = `0.1.0`、compose 実行、タグ一致・不一致、workflow YAML 構文
- PR: #77
- マージ: Squash `4e3e43c`
- main 検証: ruff 成功、pytest 292 passed
- 運用影響: 実際の GHCR 公開は `v*` タグ push まで発生しない。公開範囲は GitHub Packages 設定、イメージは linux/amd64 のみ

### #73 直近機能のハードニングとレビュー

- 対象: Career / Knowledge / Coding Agent / GUI / Docker
- GUI 知識検索: タグを NFKC・casefold・`#` 除去で正規化し、短語 LIKE の `%` / `_` / `\` をエスケープ。`tag=AI` が `ai` に一致し、`q=%` の全件一致を解消
- GUI サーバー: Host ヘッダーの userinfo と不正な IPv6 を拒否。例外でハンドラが落ちないよう修正
- Career: 日付列に `datetime` を渡した場合、Asia/Tokyo の日付のみ保存。日時文字列が混入して比較・集計が壊れる問題を修正
- Coding Agent: パッチ対象の `.git`、`..`、絶対パス、Windows ドライブ、NUL を適用前に拒否
- Docker: compose に `cap_drop: ALL`、`no-new-privileges`、read-only root、`/tmp` tmpfs を追加。`.dockerignore` に秘密情報を追加
- CI: compose 設定検証と runtime uid=10001 の検証を追加
- テスト: ruff 成功、pytest 289 passed（+5）。Docker runtime `--help`、`gui --check`、compose GUI `/healthz` 200 を確認
- PR: #74
- マージ: Squash `52eb262`
- main 検証: ruff 成功、pytest 289 passed
- 運用影響: 読み取り専用 root のため、将来コンテナ内の `/app` や `/home` に書き込む機能は compose 調整が必要

### #70 Docker パッケージング（CLI/GUI）

- 変更: `Dockerfile`, `compose.yaml`, `.dockerignore`, `.github/workflows/ci.yml`, `services/gui_server.py`, `ryotaos/gui_cli.py`
- 構成: Python 3.12 slim の `runtime` / `test` マルチステージ。git 入り、非 root（uid/gid 10001）。データ・ログ・個人設定は `.dockerignore` で除外
- Compose: CLI 用 `ryotaos`、GUI 用 `gui` プロファイル。`./data` / `./logs` を bind、`./config` は読み取り専用。UID/GID を環境変数でホストに合わせられる
- GUI: `--allow-container-bind` を追加。`0.0.0.0` / `::` のみ許可し、通常時は loopback のみ。ホスト公開は `127.0.0.1`、Host 制限は維持
- CI: Docker test イメージで ruff + pytest、runtime イメージで `--help` を実行
- テスト: ruff 成功、pytest 284 passed。同一サイズ・同一 mtime のテストファイルが Docker 上で fingerprint 衝突するため、テストデータのサイズを分離
- 統合スモーク: `docker build --target test` 内で 284 passed、runtime `--help`、`docker compose run --rm ryotaos gui --check`、GUI コンテナの `/` 200 と `/healthz` ok
- PR: #71
- マージ: Squash `3d67022`
- main 検証: ruff 成功、pytest 284 passed
- 運用影響: なし。既存データは変更せず、コンテナは明示実行時のみ
- 注意: 講義パイプライン（mlx-whisper / ffmpeg）と `gh` はイメージに含まない。GUI の外部公開は行わない

### #67 読み取り専用ローカルGUI（学習・フィットネス・就活・知識・計画）

- 変更: `core/gui_data.py`, `services/gui_server.py`, `ryotaos/gui_cli.py`, `ryotaos/cli.py`, GUIテスト
- 機能: `ryotaos gui`（既定 `127.0.0.1:8765`）、概要 / 学習 / フィットネス / 就活 / 知識 / 計画の HTML ページ、`--check`
- 概要: 各DBの集計、直近14日の予定、DBの有無と `user_version`
- 知識: 一覧、FTS5検索（3文字未満はLIKE）、タグ絞り込み、詳細表示
- 安全: SQLite `mode=ro`、DB未作成時はファイルを作らない、GET/HEADのみ、loopback bind + Host制限、HTMLエスケープ、CSP/nosniff/no-store/frame拒否
- 依存: Python標準ライブラリのみ。JavaScript・CDN・外部通信なし
- テスト: ruff 成功、pytest 283 passed。DB未作成時にファイルを作らないこと、読み取り前後でDBハッシュが不変なこと、HTTPの405/404/403、XSSエスケープ、CLI検証を確認
- 統合スモーク: 一時データで全ページ 200、検索・詳細表示、POST 405、Host 制限 403、`--check` 成功
- PR: #68
- マージ: Squash `0679930`
- main 検証: ruff 成功、pytest 283 passed
- 運用影響: なし。読み取り専用でDBを変更しないため Watcher / 講義ジョブは再起動不要
- 注意: GUIからの書き込み・認証・ページネーション・グラフは未実装。loopback専用で、外部公開しない

### #64 Coding Agent（dry-runオーケストレーション）

- 変更: `agents/coding_agent.py`, `ryotaos/coding_cli.py`, `ryotaos/cli.py`
- 機能: リポジトリ状態、ブランチ名生成、unified diff検証、テストコマンド推定、plan/apply/status、Issue読み取り
- CLI: `code plan`（読み取り専用）/ `code apply`（明示時のみ）/ `code status`
- 安全: シェル実行なし、git許可コマンドのみ、dirty/base不在/ブランチ重複/パッチ不正/テスト失敗で停止。commit/push/PR/merge/force-push/削除は行わない
- Issue: `gh issue view` の読み取りのみ。gh未導入・未認証時はエラー
- テスト: ruff 成功、pytest 272 passed
- 統合スモーク: 一時Gitリポジトリで plan→apply→テスト成功、ブランチ作成・ファイル変更・未commitを確認
- PR: #65
- マージ: Squash `9d8fef8`
- main 検証: ruff 成功、pytest 272 passed
- 運用影響: なし。リポジトリ操作は明示実行時のみ
- 注意: コード生成は行わない。`--test` は任意コマンド。テスト失敗時は変更をworktreeに残す。自動commit/push/PRは未実装

### #61 Knowledge Management（ローカル取り込み・検索・Obsidian書き出し）

- 変更: `core/knowledge.py`, `ryotaos/knowledge_cli.py`, `skills/knowledge/knowledge_base.py`, `ryotaos/cli.py`, `skills/registry.py`, `agents/main_agent.py`
- 機能: 知識ソース登録、抽出的要約、タグ、FTS5 trigram検索、Markdown/テキスト/PDF取り込み、Obsidian向けMarkdown書き出し、統計
- DB: `data/knowledge.db` を新設（他DBと分離、`user_version` 1）。本文SHA-256で重複防止
- 取り込み: `.md` / `.markdown` / `.txt` / `.pdf`。PDFは `pdftotext` がある場合のみ。Markdown frontmatterのtitle/tagsを読取
- 出力: `knowledge add/import/list/search/show/edit/tag/tags/stats/export`、`knowledge.base` Skill、Main Agentの検索・一覧・統計ルーティング
- 安全: 外部API・LLM・ネットワーク取得なし。書き出しは指定ディレクトリのみ。削除・任意シェル実行なし
- テスト: ruff 成功、pytest 259 passed
- 統合スモーク: 登録→検索→書き出し→再取り込み→統計、`user_version` 1 / integrity ok
- PR: #62
- マージ: Squash `df57512`
- main 検証: ruff 成功、pytest 259 passed
- 運用影響: なし。読み取り・追記のみのため Watcher / 講義ジョブは再起動不要
- 注意: PDFはpoppler依存。要約は抽出的。YouTube/URL自動取得、外部LLM要約、埋め込み検索、Obsidian双方向同期は未実装

### #58 Main Agent Integration（自然言語ルーティング）

- 変更: `agents/main_agent.py`, `ryotaos/agent_cli.py`, `ryotaos/cli.py`
- 機能: 自然言語の意図判定、スロット抽出、読み取り即時実行、書き込み承認、確認質問、未対応時の候補提示
- CLI: `agent ask/route/intents`
- 対象: 学習記録・分析・進捗、日次/週次計画・レビュー・繰越、筋トレ記録・目安・状況・種目、就活の期限・状況・面接・企業・応募・TODO
- 安全: 外部API・LLMなし。登録済み Skill のみ実行。書き込みは `--execute` 必須。削除・外部送信・任意シェル実行なし
- テスト: ruff 成功、pytest 242 passed
- 統合スモーク: `agent intents/route/ask`、学習記録、筋トレ記録、就活期限・状況、TODO追加、`--json`、`--execute`
- PR: #59
- マージ: Squash `1968fbc`
- main 検証: ruff 成功、pytest 242 passed
- 運用影響: なし。読み取り・追記のみのため Watcher / 講義ジョブは再起動不要
- 注意: キーワードベースのため表現によっては未対応・誤判定があり得る。複数ステップ分解・長期記憶・LLM意図判定は未実装

### #55 Career System（企業・応募・選考・面接・分析）

- 変更: `core/career.py`, `ryotaos/career_cli.py`, `skills/career/application_tracker.py`, `skills/career/interview_manager.py`, `skills/career/career_analytics.py`, `ryotaos/cli.py`, `skills/registry.py`
- 機能: 企業情報・検索、応募、8種の選考ステータスと履歴、ES期限、面接日程、質問・逆質問、企業研究メモ、応募ごとのTODO、期限一覧、期間別分析
- 重複防止: 企業は正規化名、応募は企業×職種で一意
- 日時: Asia/Tokyo。面接日時は `+09:00` の ISO 8601
- DB: `data/career.db` を新設（`jobs.db` / `study.db` / `fitness.db` と分離、`user_version` 1）。追記中心
- 出力: `career company/applications/interview/question/task/deadlines/summary`、`career.applications` / `career.interviews` / `career.analytics` Skill
- テスト: ruff 成功、pytest 235 passed
- 統合スモーク: 企業→応募→ステータス変更→面接→逆質問→TODO→deadlines→summary。`career.db` の `user_version` 1 / integrity ok、他DB未作成、`skills specs` が career 3 Skill を返す
- PR: #56
- マージ: Squash `953bb38`
- main 検証: ruff 成功、pytest 235 passed
- 運用影響: なし。読み取り・追記のみのため Watcher / 講義ジョブは再起動不要
- 注意: 就活情報は個人情報を含むためローカルのみ。外部API送信なし。ES本文・自己分析・OB/OG・SPI計画・カレンダー連携は未実装

### #35 SQLite 接続リーク修正

- 背景: Watcher が 8 本処理した時点で `Too many open files`
- 原因: sqlite3 の context manager は commit するが close しない
- 変更: `core/state.py` に `_connection()` を追加し、全 DB 操作で close を保証
- テスト: ruff 成功、pytest 98 passed。400 回の連続操作で FD 増加 0
- PR: #36
- マージ: Squash `7fa4d7e`
- 運用影響: 中。Watcher を一時停止して修正を適用し、再登録

### 自動マージとサービス更新

- マージ順: #25 → #36 → #32 → #33 → #34
- 方式: すべて Squash Merge
- 依存 PR: #33 / #34 は base を main に変更し、main を取り込んで CI を再実行
- main 検証: ruff 成功、pytest 134 passed
- 統合スモーク:
  - `skills specs` が 2 Skill を返す
  - 要約: 5 要点 / 10 キーワード
  - ノート: 要約を取り込み、約 13KB の Markdown を生成
- サービス更新:
  - 更新前: Watcher 停止、DB integrity ok、DONE 14 / FAILED 1 / TRANSCRIBING 1
  - 更新後: main から再登録、pid 15559、state running
  - 再開: 停止中ジョブを attempts 2 で再開し DONE
  - 生成物: 音声を再利用、文字起こし 120 行、原動画を lectures へ移動
  - 接続: open files 144、jobs.db の常時オープン 0
  - DB: integrity ok、DONE 15 / FAILED 1 / TRANSCRIBING 1
- データ影響: 既存音声・文字起こし・原動画の削除・上書きなし

### #29 マージ後のサービス復旧

- main: `4a6ab7c`（#29 / #40 マージ後）
- 安全確保のため Watcher を停止。停止直前に開始した OS 1_2 が CONVERTING で残ったため、
  `lecture process` で再開し DONE（attempts 2）
- `Tp5 2026 4.mp4` を `jobs retry` で DONE（attempts 2）
- 出力: 音声・文字起こし・lecture を作成し、原本を `data/university/.../lectures/` へ移動
- 上書き: 既存の音声・文字起こし・原動画の削除・上書きなし
- Watcher 再登録: pid 18116、state running
- 追加処理: OS 1_3 は DONE。DB 講義 2 本は科目判定できず NEEDS_REVIEW
- DB: integrity ok、DONE 25 / FAILED 0 / NEEDS_REVIEW 2
- 接続: open files 144、`jobs.db` の常時オープン 0
- 残存: 中断した変換の一時 `.part.m4a` が 1 件。生成物ではない

### 継続監視

- `Tp5 2026 4.mp4` は attempts 2 で DONE。追加の復旧待ちジョブはない。
- 科目判定できない DB 講義 2 本は `NEEDS_REVIEW`。科目を確認してから個別に処理する。
- 中断した変換の一時 `.part.m4a` の扱いを決める。
- 既存生成物を上書きしない。

## 次回更新時の確認項目

- main の最新コミットとテスト数
- 稼働中サービスの pid / state
- DONE / FAILED / NEEDS_REVIEW の件数
- SQLite integrity と FD 数
- 復旧待ちジョブの有無
- データ削除・上書きの有無

### #83 Main Agent × GUI 読み取り専用連携

- 変更: `agents/main_agent.py`, `agents/explain.py`, `core/agent_log.py`, `core/skill_validation.py`, `services/gui_server.py`, `ryotaos/agent_cli.py`, `tests/test_agent_gui.py`, `tests/test_skill.py`
- 機能: GUI `/assistant` から自然言語で既存 Skill を読み取り実行。意図・Skill・payload・確信度・日本語説明を表示。書き込みはプレビュー表示のみで実行しない。
- 安全: `readonly_only=True` で書き込みを拒否。Skill 実行前に action・型・長さ・入れ子を検証。実行ログはローカル JSONL に限定し、payload は保存しない。
- テスト: ruff 成功、pytest 303 passed
- PR: #84
- マージ: Squash `566f4f0`
- 注意: Approval-first Write 実装前のため、書き込み・認証・確認トークンは未実装。書き込みフェーズは別Issueとする。

### #85 Daily Assistant

- 変更: `agents/daily_assistant.py`, `ryotaos/daily_cli.py`, `skills/personal/daily.py`, `services/gui_server.py`, `agents/main_agent.py`, `agents/explain.py`, `tests/test_daily_assistant.py`, `tests/test_agent_gui.py`, `tests/test_main_agent.py`
- 機能: 今日の学習・復習・試験・課題・就活の期限/面接/TODOを横断し、期限切れ・今日・重要度・見積時間で優先順位を付与。GUI `/daily`、CLI `ryotaos daily`、Main Agent「今日のまとめ」から利用可能。
- 安全: DB未作成時にDBを作成しない。読み取り前後でDBハッシュ不変。筋トレ予定・開発Issue・目標は未登録として表示し、生成しない。
- テスト: ruff 成功、pytest 307 passed
- PR: #86
- マージ: Squash `f9aa395`
- 注意: 筋トレ予定・開発Issue・目標の実データ連携は未実装。書き込みは行わない。

### #87 Approval-first GUI Write 設計レビュー

- 変更: `docs/approval_first_gui_write_review.md`, `docs/current_status.md`
- 内容: 認証・セッション・CSRF・承認トークン・二重実行・TOCTOU・クラッシュ復旧・監査・Docker/loopback・操作レジストリの不足を重大度付きで整理。
- 結論: Write foundation は実装可能だが、認証方式・書き込み有効化・保持期間・許可操作のユーザー承認前に書き込みを実装しない。
- テスト: ドキュメントのみ

### #89 Exam Question Generator

- 変更: `core/exam_generator.py`, `ryotaos/exam_cli.py`, `skills/university/exam_generator.py`, `agents/main_agent.py`, `agents/explain.py`, `services/gui_server.py`, `ryotaos/cli.py`, `skills/registry.py`, `tests/test_exam_generator.py`, `README.md`
- 機能: Markdown ノートの見出し・定義・箇条書き・強調語、および過去問の Q/A から、出典・解答・解説・タグ・難易度付きの問題を生成。CLI `exam generate`、Skill `university.exam`、Main Agent「試験問題を作って」、GUI `/exam` に対応。
- 弱点候補: Study Analytics を `readonly=True` で読み、試験までの日数・計画不足・期限切れタスク・学習記録の有無・出題タグを表示。解答履歴は保存しないため正答率分析は行わない。
- 安全: 外部API・LLMなし。DB書き込みなし。生成結果は `--out` 指定時のみ保存し、既存ファイルは `--force` なしで上書きしない。出典のない問題は生成しない。
- テスト: ruff 成功、pytest 318 passed。CLI/Skill/Main Agent/GUI、重複排除、上書き拒否、DBハッシュ不変を確認。
- PR: #90
- マージ: Squash `7a5106f`
- main 検証: ruff 成功、pytest 318 passed
- 注意: 現時点の問題形式は定義・用語・穴埋め・過去問 Q/A。選択式、正答率履歴、PDF/画像取り込みは未実装。

### #92 Smart Notifications

- 変更: `core/notifications.py`, `ryotaos/notify_cli.py`, `skills/personal/notifications.py`, `agents/main_agent.py`, `agents/explain.py`, `services/gui_server.py`, `ryotaos/cli.py`, `skills/registry.py`, `tests/test_notifications.py`, `README.md`
- 機能: 学習タスク、復習、試験、就活ES期限、面接、就活TODOから通知候補を生成。重大度 critical/high/medium/low、期限、残り日数、理由、推奨アクションを付与。CLI `notify`、Skill `personal.notifications`、Main Agent「通知」、GUI `/notifications` に対応。
- 安全: DB未作成時は作成しない。既存DBは読み取り専用。外部通知・メール送信・外部API・既読/スヌーズ保存なし。
- テスト: ruff 成功、pytest 324 passed。重複排除、期限順、Horizon、DBハッシュ不変、CLI JSON、Main Agent、GUI を確認。
- PR: #93
- マージ: Squash `b8be72a`
- main 検証: ruff 成功、pytest 324 passed
- 注意: アプリ内の通知候補のみ。OS通知や永続的な既読管理は未実装。

### #95 Knowledge Search 出典付き抜粋回答

- 変更: `core/knowledge.py`, `ryotaos/knowledge_cli.py`, `skills/knowledge/knowledge_base.py`, `agents/main_agent.py`, `agents/explain.py`, `tests/test_knowledge.py`, `tests/test_knowledge_cli.py`, `tests/test_main_agent.py`, `README.md`
- 機能: `KnowledgeStore.ask` が既存検索の候補本文・要約を文単位でスコアリングし、質問語に合う抜粋回答と出典（ID・タイトル・種別・タグ・URL）を返す。CLI `knowledge ask`、Skill `knowledge.base` の `ask`、Main Agent「知識に質問「...」」に対応。
- 安全: 外部LLM・埋め込み・外部APIなし。回答文は既存ソースの文のみ。`readonly=True` で検索・一覧・統計・回答・詳細表示がDBを作成・更新しない。DBなしではエラー。
- テスト: ruff 成功、pytest 327 passed。回答の引用、スコア、タグ絞り込み、readonly、DB未作成、CLI、Main Agent を確認。
- PR: #96
- マージ: Squash `db0176e`
- main 検証: ruff 成功、pytest 327 passed
- 注意: 抽出回答は文単位で、複数文の推論・要約の再生成は行わない。日本語の助詞付き質問はトークン分割でフォールバックする。

### #98 Fitness Analytics

- 変更: `core/fitness.py`, `ryotaos/fitness_cli.py`, `skills/health/fitness.py`, `agents/main_agent.py`, `agents/explain.py`, `core/gui_data.py`, `services/gui_server.py`, `tests/test_fitness.py`, `tests/test_fitness_cli.py`, `tests/test_main_agent.py`, `tests/test_gui_data.py`, `README.md`
- 機能: 前期間とのセッション/ボリューム比較、週別推移、部位別・種目別集計、全期間の推定1RM最高記録（Epley）、体重・体脂肪率の変化、睡眠・疲労平均、ハイライト・警告を返す。CLI `fitness analytics`、Skill `health.fitness` action `analytics`、Main Agent「フィットネス分析」、GUI `/fitness` の28日分析に対応。
- 安全: 読み取り専用。DB未作成時は作成せず記録なしを返す。ウォームアップ除外、外部API・LLMなし。推定1RMは目安であり医療的助言ではない。
- テスト: ruff 成功、pytest 330 passed。前期間比較、PR、readonly、DB未作成、CLI/Skill/Main Agent/GUIを確認。
- PR: #99
- マージ: Squash `4db17c7`
- main 検証: ruff 成功、pytest 330 passed
- 注意: 週別推移は7日バケット。体重・体脂肪は期間内の最初と最後の記録を比較する。

## 2026-12-16

### #101 Approval-first GUI Write foundation（Phase 1）

- 変更: `core/gui_write.py`, `tests/test_gui_write.py`
- 機能: 操作DB（`data/gui_operations.db`）、状態機械、原子的な承認トークン消費、TOCTOUスナップショット、監査ハッシュチェーン（90日保持）、セッション/CSRF、Lowリスク5操作レジストリ。
- 安全: 書き込みルート未登録。ドメインDBへの書き込みなし。DB/ログは0600、親ディレクトリは0700。
- テスト: ruff 成功、pytest 成功。状態遷移、二重実行、期限切れ、改ざん、監査チェーン、権限を確認。
- PR: #102 / マージ: Squash `a3328ac`

### #103 Approval Center / Agent Action Preview / Audit Dashboard（Phase 2A）

- 変更: `services/approval_flow.py`, `services/gui_write_server.py`, `services/gui_server.py`, `ryotaos/gui_cli.py`, `core/gui_write.py`, `tests/test_approval_workflow.py`
- 機能: `gui --enable-dry-run` で承認待ち一覧、詳細/承認/拒否、監査ダッシュボードとハッシュチェーン検証、操作案プレビューを提供。ローカルトークンファイル + セッションCookie、全POSTでCSRF/Origin検証。
- 安全: ドメインDBは変更しない。Dry-run実行の結果は本番成功とみなさない。 approveは条件付きUPDATEで競合を拒否。
- テスト: ruff 成功、pytest 成功。正常承認、拒否、期限切れ、トークン再利用、別セッション、CSRF不一致、改ざん、同時承認、DBロック、監査整合性、XSSを確認。
- PR: #108 / マージ: Squash `d76db3a`

### #104 Dry-run Simulator / Duplicate Protection（Phase 2B）

- 変更: `core/gui_write.py`, `services/approval_flow.py`, `services/gui_write_server.py`, `tests/test_approval_workflow.py`
- 機能: 操作レコードを作らない `/write/dry-run`、Idempotency Key による再送・複数タブの重複排除。
- 安全: シミュレーションは入力検証・影響範囲・リスク判定のみ。ドメインDB・操作DBとも変更しない。
- テスト: ruff 成功、pytest 成功。同一キー再利用、同時プレビュー、クラッシュ後再試行を確認。
- PR: #109 / マージ: Squash `b99755f`

### #105 Notification Center / Execution History（Phase 2C）

- 変更: `services/approval_flow.py`, `services/gui_write_server.py`, `tests/test_approval_workflow.py`
- 機能: 承認待ち・期限間近・実行待ち・成功・失敗・要再試行を種別と操作IDで重複排除して表示。
- 安全: GUI内の通知のみ。外部通知サービスは使用しない。
- テスト: ruff 成功、pytest 成功。状態網羅と重複排除を確認。
- PR: #110 / マージ: Squash `72049af`

### #106 Undo設計 / Batch Approval dry-run（Phase 2D）

- 変更: `services/approval_flow.py`, `services/gui_write_server.py`, `tests/test_approval_workflow.py`
- 機能: 訂正履歴を残す取り消し設計（削除しない）、低リスク・未変更のみを対象とする一括承認と最終確認、部分失敗の個別表示。
- 安全: 高リスクは一括承認対象外。Undoは設計のみで実行しない。ドメインDB変更なし。
- テスト: ruff 成功、pytest 成功。対象外除外、部分失敗、最終確認必須を確認。
- PR: #111 / マージ: Squash `3025266`

### #107 Natural Language Actions（Phase 2E）

- 変更: `agents/natural_actions.py`, `agents/main_agent.py`, `ryotaos/agent_cli.py`, `services/gui_write_server.py`, `tests/test_natural_actions.py`
- 機能: 自然言語から学習・筋トレ・就活の構造化操作案を生成し、スキーマ検証とプレビューまで行う。`agent propose` と GUI `/write/agent` に対応。
- 安全: 曖昧な入力は確認を求め、確定しない。操作案生成時はDBを変更しない。実行は承認フロー経由のみ。
- テスト: ruff 成功、pytest 成功。3例、未知入力、確認必須、CLI/GUIを確認。
- PR: #112 / マージ: Squash `712dd11`
- 注意: 本番ドメインDBへの書き込みは未実装・未承認。Dry-runのみ。

### #114 Agent Control Center（読み取り専用）

- 変更: `core/agent_control.py`, `services/gui_server.py`, `tests/test_agent_control.py`, `tests/test_gui_server.py`, `docs/agent_control_center.md`, `docs/current_status.md`
- 機能: `/control` で Agent 状態、実行中ジョブ、承認待ち、実行履歴、エラーを横断表示。承認待ちの詳細・監査は既存 Approval Center / Audit Dashboard へ誘導。
- 安全: 既存 SQLite を `mode=ro` + `query_only=ON` で読み取り、DB 未作成時は作成しない。停止・再開は承認フロー経由の設計のみで未実行。payload は表示しない。
- テスト: ruff 成功、pytest 370 passed。集約、DB 非作成、ジョブ・承認・エラー、GUI 表示を確認。
- PR: #115

### #119 Multi-Agent Phase 1 - Agent Role Registry

- 変更: `core/agent_roles.py`, `tests/test_agent_roles.py`, `docs/multi_agent_company.md`, `docs/current_status.md`
- 機能: CEO / CTO / PM / Engineer / QA / Security / UI-UX / DevOps の8役職を定義。責務・判断基準・Skill・実行権限・出力スキーマ・レビュー観点を持つ。
- 安全: どの役職も安全ルールを無効化できない（`can_override_safety=False`）。読み取り専用で、LLM 呼び出し・DB 書き込み・外部通信なし。
- テスト: ruff 成功、pytest 383 passed。役職数、Skill 整合性、権限、安全不変条件、意見スキーマを確認。
- PR: #125

### #126 Local LLM Provider（Ollama）

- 変更: `core/llm.py`, `ryotaos/llm_cli.py`, `ryotaos/cli.py`, `core/config.py`, `config/settings.example.json`, `tests/test_llm.py`, `tests/test_config.py`, `docs/local_llm_provider.md`, `docs/model_evaluation.md`
- 機能: Ollama 接続、モデル一覧・詳細・ライセンス、推論、Tool Calling、JSON、タイムアウト、推論時間・メモリ計測。`llm status/models/show/chat/bench`。
- 安全: 既定は loopback のみ。有料 API への自動フォールバックなし。モデル自動ダウンロードなし。
- 評価: `gemma2:2b` 約33〜40 tok/s/1.8GB、`qwen2.5-coder:14b` 約6 tok/s/9.5GB。32B はメモリ不足で未実行。
- テスト: ruff 成功、pytest 391 passed。モック接続、失敗、タイムアウト、不正 JSON、Tool Calling を確認。
- PR: #127

### #117 Local Coding Agent（MVP）

- 変更: `core/tools.py`, `agents/local_coding_agent.py`, `ryotaos/coding_cli.py`, `tests/test_tools.py`, `tests/test_local_coding_agent.py`, `docs/local_coding_agent.md`, `README.md`
- 機能: 安全な Tool Registry（workspace制限・権限・サイズ制限・秘密情報拒否・timeout・実行ログ）、生成→テスト→最大3回修正、native/JSON Tool Calling、重複実行防止。
- 安全: `data/workspace` のみ操作。任意シェル禁止。commit/push/PR/merge は行わない。有料 API フォールバックなし。
- 実機: `qwen2.5-coder:14b` で hello.py + pytest を 7 ステップ・約98秒で生成し、テスト成功。絶対パスは Tool が拒否。
- テスト: ruff 成功、pytest 412 passed。
- PR: #128

## 2026-12-17

### #129 Web App Generator（MVP）

- 変更: `services/web_app_generator.py`, `ryotaos/coding_cli.py`, `tests/test_web_app_generator.py`, `docs/web_app_generator.md`, `README.md`, `docs/current_status.md`
- 機能: 自然言語の仕様から TODO アプリ（FastAPI + SQLite + React/Vite + Docker Compose）をテンプレート生成。`code webapp --spec --workspace --title --force --json`。
- 安全: 出力先は `data/workspace` 配下のみ。既存ファイルは `--force` なしで拒否。秘密情報・`.env` は生成しない。タイトルをサニタイズし、単一パス置換でプレースホルダ再展開を防ぐ。commit / push / PR / merge は行わない。
- 制限: MVP は TODO アプリのみ。認証・マイグレーション・本番デプロイ・GUI 連携は未実装。
- テスト: ruff 成功、pytest 432 passed（Web App Generator 20 件）。
- PR: #130 / マージ: Squash `eb24d10`

### #132 Web App Generator E2E 検証とテンプレート改善

- 変更: `services/web_app_generator.py`, `scripts/webapp_e2e.py`, `tests/test_web_app_generator.py`, `docs/web_app_generator.md`, `docs/web_app_generator_e2e.md`, `README.md`
- テンプレート改善: `/healthz` 追加、`frontend/Dockerfile`、`frontend/src/filter.ts` + Vitest テスト、`backend`/`frontend` の `.dockerignore`、Compose ポートを `127.0.0.1` に限定。
- E2E: `data/workspace/webapp-e2e` で生成 → backend pytest 3 passed → npm test 3 passed → npm run build 成功 → FastAPI 起動・`/healthz`・SQLite CRUD → Docker Compose 起動・frontend 200 を確認。自動スクリプトは `--skip-docker` でも成功。
- 安全: 上書きは `--force` なしで拒否、`../` 等のワークスペース外指定を拒否、外部公開なし。
- テスト: ruff 成功、pytest 433 passed（テンプレート検証 1 件追加）。
- PR: #133 / マージ: Squash `97df857`

### #120 Multi-Agent Review（Phase 2）

- 変更: `agents/multi_agent_review.py`, `ryotaos/review_cli.py`, `ryotaos/cli.py`, `tests/test_multi_agent_review.py`, `docs/multi_agent_review.md`, `docs/multi_agent_company.md`, `README.md`
- 機能: 既存 8 役職レジストリを再利用し、unified diff とテストログから役職別レビュー（評価・根拠・懸念・代替案・推奨判断）を生成。通常は PM / CTO / Engineer / QA、重要変更は Security / DevOps を追加。`review --diff --test-log [--important] [--json]`。
- 判定: 危険パターン・秘密情報・削除・認証関連は `needs_user_approval`、テスト失敗・テスト結果未提供は `request_changes`。各役職の `opinion` は既存 `OPINION_SCHEMA` で検証。
- 安全: 読み取り専用・LLM/外部 API/DB 書き込みなし。決定論的ルールのみ。
- テスト: ruff 成功、pytest 449 passed（Multi-Agent Review 16 件）。
- PR: #134 / マージ: Squash `d69918f`

### #135 Focus & Behavior Optimization System（Soft Focus MVP）

- 変更: `core/focus.py`, `ryotaos/focus_cli.py`, `ryotaos/cli.py`, `tests/test_focus.py`, `tests/test_focus_cli.py`, `docs/focus_system.md`, `README.md`
- 機能: 学習目標、集中セッション（開始/終了/中断/振り返り/一覧）、同意ベースのアプリ使用ログ、当日状況、期間分析、ルールベースの Soft Focus 提案を `data/focus.db` に保存。`focus goal/consent/app/session/status/analyze/suggest`。
- 安全: アプリ使用ログは `--confirm` による明示同意後のみ収集し、同意撤回後も既存ログを保持。アプリの強制終了・制限・外部送信・LLM/有料 API は行わない（`enforce_app_blocking=False`）。macOS の強制制限は OS 権限/API 確認後に別 Issue。
- テスト: ruff 成功、pytest 463 passed（Focus 14 件）。同意なし拒否、撤回後の保持、セッション/中断/振り返り、期間分析、提案、CLI の JSON/検証エラーを確認。
- PR: #136 / マージ: Squash `9c495e6`

### #138 Focus GUI（Phase 1）

- 変更: `core/focus.py`, `ryotaos/focus_cli.py`, `core/gui_data.py`, `services/gui_server.py`, `services/gui_write_server.py`, `services/approval_flow.py`, `core/gui_write.py`, `ryotaos/gui_cli.py`, `docs/focus_gui.md`, `docs/focus_system.md`, `README.md`, tests
- 機能: `/focus` で現在状態・今日の集中時間・実集中時間・目標・7日分析・提案・履歴を表示。`/write/focus` から開始、一時停止、再開、終了、科目/目標/既定集中時間設定をプレビュー→承認→実行。
- 安全: 既定は読み取り専用。`--enable-focus-write` は loopback 限定で `focus.*` のみ実際に `focus.db` へ反映し、他操作は拒否。`--enable-dry-run` は従来どおり全操作 Dry-run。`/focus` は `mode=ro` で DB 非作成・無変更。
- データ: Focus DB をスキーマ v2 に更新。`focus_breaks` と `paused_at` で一時停止区間を管理し、休憩を除いた実集中時間を計算。目標に科目・既定セッション時間を追加。
- テスト: ruff 成功、pytest（新規テスト含む）成功。承認フロー経由の Focus 実書き込み、非 Focus 操作拒否、Dry-run 維持、休憩除外、読み取り専用 DB 不変を確認。
- PR: #143 / マージ: Squash `cf01fa4`

### #139 Adaptive Focus（Phase 2）

- 変更: `core/focus.py`, `ryotaos/focus_cli.py`, `core/gui_data.py`, `services/gui_server.py`, `services/gui_write_server.py`, `services/approval_flow.py`, `core/gui_write.py`, `docs/focus_adaptive.md`, `docs/focus_gui.md`, `README.md`, tests
- 機能: Focus DB スキーマ v3（`focus_app_switches`, `focus_settings`）。同意後のアプリ切り替え記録、時間帯別（Asia/Tokyo）分析、休憩からの復帰時間、期間/週次の目標達成率を追加。`focus adaptive show` と `focus adaptive apply --confirm`、GUI の分析表示と承認フロー適用。
- 安全: 提案は理由・根拠・`requires_user_approval: true` を返し、自動変更しない。`apply` は `--confirm` 必須、GUI は `focus.adaptive.apply` のプレビュー→承認→実行で loopback の `--enable-focus-write` のみ。娯楽アプリ警告はローカル設定の表示フラグで、アプリ強制終了・制限・OS 設定変更は行わない。既存 DB は追加テーブルのみで v3 移行。
- テスト: ruff 成功、pytest 成功。同意なし拒否、切り替え/復帰/時間帯/目標達成分析、提案の根拠と未適用、確認なし拒否、適用後の設定保持、v2→v3 移行、CLI/GUI 承認フローを確認。
- PR: #144 / マージ: Squash `466aa5d`

### #140 Focus Experiment（Phase 3）

- 変更: `core/focus.py`, `ryotaos/focus_cli.py`, `core/gui_data.py`, `services/gui_server.py`, `services/gui_write_server.py`, `services/approval_flow.py`, `core/gui_write.py`, `docs/focus_experiment.md`, `docs/focus_gui.md`, `README.md`, tests
- 機能: Focus DB スキーマ v4（`focus_experiments`, `focus_experiment_runs`）。`focus experiment create/list/record/compare` を追加し、集中時間・中断回数・進捗率・主観的集中度・疲労度を条件 A/B ごとに平均比較。終了済みセッションからの記録自動補完、GUI の比較表・注意書き表示、承認フローの作成/記録を追加。
- 安全: 比較は自己記録の傾向であり `conclusive: false` を常に返す。各条件3回未満はデータ不十分として判断を保留し、十分でも因果関係を断定しない。既存 DB は追加テーブルのみで v4 移行、記録は追記専用。外部送信・アプリ制限なし。
- テスト: ruff 成功、pytest 成功。実験作成/記録/比較、不十分データ判定、非断定・注意書き、入力検証、進行中セッション拒否、v2→v4 移行、CLI/GUI/承認フローを確認。
- PR: #145 / マージ: Squash `a70a0b8`

### #141 macOS App Restriction 調査（Phase 4・docs のみ）

- 変更: `docs/macos_app_restriction.md`, `README.md`, `docs/development_log.md`
- 内容: Screen Time API（FamilyControls / ManagedSettings / DeviceActivity）の対応 OS・entitlement・Mac Catalyst の Sandbox 制約、INFocusStatusCenter の限界、NSWorkspace による観測、NSRunningApplication の Sandbox 制約、代替案、実装時の必須ゲートを整理。
- 判断: 現時点で強制終了・アプリブロック・OS 設定変更は実装しない。OS 保護機構の回避・非 Sandbox 化・権限昇格は禁止。将来の自動化はユーザー主導の Shortcuts/Focus 案内または同意済みローカル観測に限定し、別 Issue とユーザー承認を必須にする。
- テスト: docs のみのためコード変更なし。ruff / 既存 pytest 成功。
- PR: #146 / マージ: Squash `58a8c39`

### #142 iPhone PWA（Phase 5）

- 変更: `services/gui_server.py`, `services/gui_assets/`, `tests/test_pwa.py`, `docs/pwa_iphone.md`, `README.md`, `docs/current_status.md`
- 内容: manifest、Service Worker、PWA 登録スクリプト、192/512/apple-touch アイコン、iPhone 向けレスポンシブ CSS、必要最小限の CSP 追加（`default-src 'none'` 維持）、docs 追加。
- 方針: 個人データを含むページ・書き込み系・API は Service Worker でキャッシュしない。外部送信・外部 URL・認証変更・公開設定の自動変更なし。
- テスト: ruff 成功、pytest 成功。manifest/アイコン PNG/Service Worker 非キャッシュ/同一オリジン登録/CSP/HEAD/404 を確認。
- PR: #147 / マージ: Squash `8de9d7a`


### #149 Focus × Study Integration

- 変更: `core/focus.py` (v5), `core/study.py`, `core/focus_study.py`, `core/gui_data.py`, `ryotaos/focus_cli.py`, `services/gui_server.py`, `tests/test_focus_study.py`, `tests/test_focus.py`, `docs/focus_study_integration.md`, `README.md`
- 内容: 学習タスクに紐付く Focus セッション開始、終了後の review、ユーザー完了確認 (`--confirm`) 後の学習履歴追加、タスク完了または未完了分の期限・残り推定時間の繰越、二重確定防止、v4→v5 マイグレーション、`/focus` 読み取り専用 Study 連携表示。
- 方針: 集中時間だけではタスク完了・履歴更新を行わない。`auto_completed` は常に false。既存の Focus/Study/Planner/Analytics を再利用。
- テスト: ruff 成功、pytest 490 passed（#149 追加後）。
- PR: #153 / マージ: Squash `976bfd5`


### #150 Agent Control Center 強化

- 変更: `core/agent_log.py`, `agents/main_agent.py`, `core/agent_control.py`, `ryotaos/agent_cli.py`, `services/gui_server.py`, `tests/test_agent_control.py`, `tests/test_gui_server.py`, `docs/agent_control_center.md`, `README.md`
- 内容: Agent 実行ログに agent / duration_ms / model / tool_calls を後方互換で追加。Main Agent の実行時間を記録。Local Coding Agent の `data/logs/coding_agent.jsonl` を読み取り、Agent 別実行分析、Skill 呼び出し履歴、エラー分類、平均/p95 実行時間、Tool Calling 成功率、モデル使用状況、Agent 別履歴を `/control` と `agent control` に追加。
- 方針: 既存の読み取り専用設計を維持。DB・ログ・ファイルを作成/変更しない。停止・再開・承認の実行は行わない。
- テスト: ruff 成功、pytest 492 passed（#150 追加後）。
- PR: #154 / マージ: Squash `4a58cdc`


### #151 Local Coding Agent 強化

- 変更: `core/coding_requirements.py`, `core/coding_review.py`, `core/coding_evaluation.py`, `ryotaos/coding_cli.py`, `tests/test_coding_workflow.py`, `docs/local_coding_agent.md`, `docs/model_evaluation.md`, `README.md`
- 内容: 自然言語タスクから決定的に要件定義（目的・タスク・受け入れ条件・制約・対象外・リスク・テストコマンド）を生成する `code requirements` を追加。`--write` でワークスペース内に `REQUIREMENTS.md` を書き出す。`code agent --review` で変更スナップショット差分とテスト結果を既存の Multi-Agent Review に渡す。`code pr-plan` は最新ログから PR タイトル・本文・コマンドを提案するが実行しない。`code evaluate` は複数 Ollama モデルを別ワークスペースで実行し、完了・テスト・修正・重複・Tool 成功率・時間を比較する。
- 方針: 有料 API なし。ワークスペース外・秘密情報はレビュー対象外。PR 提案は `executed: false` / `requires_user_approval: true` を固定し、git / gh を実行しない。レビューは現在内容を追加行とするスナップショット差分で、厳密な変更前後 diff ではない。
- テスト: ruff 成功、pytest 502 passed（#151 追加後）。
- PR: #155 / マージ: Squash `9b39817`


### #152 iPhone 接続の安全な準備

- 変更: `core/ios_readiness.py`, `ryotaos/gui_cli.py`, `tests/test_ios_readiness.py`, `docs/pwa_iphone.md`, `README.md`
- 内容: サーバーを起動せず PWA manifest、アイコンサイズ、Service Worker の非キャッシュ方針、PWA 登録、CSP/Cache-Control、外部 URL なしを確認する `gui --readiness [--json]` を追加。iPhone 接続前の安全チェックリスト、HTTPS / Service Worker 条件、Cookie セッションなし、Mac スリープ、オフライン、外部公開・認証変更の承認ゲートを文書化。
- 方針: 既存の loopback / Host 制限、認証なしの読み取り専用設計、承認フロー既定無効を維持。外部公開・LAN 公開・認証変更・TLS 自動設定・個人データキャッシュは行わない。チェックは読み取り専用。
- テスト: ruff 成功、pytest 507 passed（#152 追加後）。
- PR: #156 / マージ: Squash `59da408`


### #158 Coding Agent E2E

- 変更: `services/coding_e2e.py`, `core/tools.py`, `agents/local_coding_agent.py`, `ryotaos/coding_cli.py`, `tests/test_coding_e2e.py`, `docs/coding_agent_e2e.md`, `README.md`
- 内容: 自然言語から要件定義、Web App Generator による TODO アプリ生成、Local Coding Agent によるテスト確認・修正、backend/frontend テスト、127.0.0.1 でのローカル起動と CRUD smoke test まで実行する `code e2e` を追加。Tool 実行に専用 Python 実行パスを渡せるようにし、既存プロジェクトを上書きしない専用ワークスペース運用を維持。
- 安全: 既存の非空ワークスペースを拒否。commit/push/PR なし。loopback 起動のみ。外部 API なし。
- 実機: `qwen2.5-coder:14b` で `code e2e --task "TODO管理Webアプリを作って" --workspace coding-e2e-todo` を実行し completed（agent 2 steps, fixes 0、backend/frontend/local smoke すべて OK）。
- テスト: ruff 成功、pytest 512 passed（#158 追加後）。
- PR: #162 / マージ: Squash `f4a6690`


### #159 Personal Insights

- 変更: `core/career.py`, `core/personal_insights.py`, `ryotaos/insights_cli.py`, `ryotaos/cli.py`, `tests/test_personal_insights.py`, `docs/personal_insights.md`, `README.md`
- 内容: 学習・集中・筋トレ・就活の既存分析を横断する読み取り専用 Personal Insights を追加。`CareerStore` に readonly 接続を追加し、DB未作成時はファイルを作らず、記録なし・分析不可を明示。提案には実データの件数・数値を根拠として付与し、データ不足時は判断を保留する。
- 安全: 外部 API・LLM・書き込み・通知送信なし。全DBを読み取り専用で開き、既存データを変更しない。既存 DB ハッシュ不変をテストで確認。
- テスト: ruff 成功、pytest 520 passed（#159 追加後）。
- PR: #163 / マージ: Squash `34f8484`


### #164 Daily Assistant × Personal Insights 統合

- 変更: `agents/daily_assistant.py`, `services/gui_server.py`, `tests/test_daily_assistant.py`, `tests/test_agent_gui.py`, `README.md`
- 内容: Daily Assistant に直近14日の Personal Insights を統合し、集中記録の平均から推奨集中時間を算出、根拠付き改善提案とデータ不足を `improvement` として返す。CLI・GUI `/daily`・Main Agent の今日のまとめに表示する。
- 安全: 既存の読み取り専用アクセスと Planning System を維持し、予定の自動変更・DB書き込み・外部送信は行わない。データ不足時は傾向を断定しない。DBハッシュ不変をテストで確認。
- テスト: ruff 成功、pytest 522 passed（#164 追加後）。
- PR: #165 / マージ: Squash `332315a`


### #166 Behavior Analysis

- 変更: `core/behavior_analysis.py`, `ryotaos/behavior_cli.py`, `ryotaos/cli.py`, `tests/test_behavior_analysis.py`, `docs/behavior_analysis.md`, `README.md`
- 内容: 時間帯別集中、アプリ利用・切り替え、中断、再開・休憩の復帰（代理指標）、計画達成率、セッション時間とページ進捗、休憩頻度、曜日別傾向、予定と実績の差を読み取り専用で分析する `behavior` CLI を追加。サンプル不足とデータ不足を明示し、アプリ用途確認の質問を返す。
- 安全: 全DB読み取り専用。アプリログの同意が無効な場合は出力しない。外部送信・LLMなし。
- テスト: ruff 成功、pytest 530 passed（#166 追加後）。
- PR: #167 / マージ: Squash `48fa10e`


### #168 Personal Improvement Loop（改善提案管理）

- 変更: `core/improvement_loop.py`, `ryotaos/improvement_cli.py`, `ryotaos/cli.py`, `core/gui_write.py`, `services/approval_flow.py`, `ryotaos/gui_cli.py`, `tests/test_improvement_loop.py`, `docs/improvement_loop.md`, `README.md`
- 内容: Behavior Analysis の実測値から根拠・対象指標・基準値・変更案・期待方向・確信度付きの改善提案を生成し、重複を `source_key` で防止する `improvement generate/list/show` を追加。採用・拒否・更新は `improvement.proposal.accept/reject/update` として Approval-first Write に登録し、`--enable-improvement-write` の loopback 起動かつ承認トークン実行時のみ `improvement.db` を更新する。
- 安全: 根拠のない提案を生成しない。データ不足時は提案なし。CLI に直接の採用・拒否・変更コマンドなし。Dry-run ではドメインDB不変、二重実行防止・状態遷移検証をテスト。
- テスト: ruff 成功、pytest 537 passed（#168 追加後）。
- PR: #169 / マージ: Squash `c436b29`


### #170 Personal Improvement Experiments

- 変更: `core/improvement_loop.py`, `core/gui_write.py`, `services/approval_flow.py`, `ryotaos/improvement_cli.py`, `tests/test_improvement_experiment.py`, `docs/improvement_loop.md`, `README.md`
- 内容: 採用済み提案の実験を追加。開始前の同じ日数分の指標・交絡要因を読み取り専用で保存し、実験期間中の実測値と比較する。期間は1〜90日（既定14日）、開始・終了・評価は `improvement.experiment.start/finish/evaluate` の Approval-first Write 経由。実験・評価結果を `improvement_experiments` に保存し、提案状態を ACTIVE → COMPLETED → EVALUATED へ遷移させる。
- 安全: サンプル不足時は `effect: unknown`、因果関係は主張せず `causality_claimed: false`、交絡要因（科目・睡眠・疲労・曜日・メモ）と制約を保存。終了予定日前の終了を拒否。Dry-run ではドメインDB不変、二重実行防止をテスト。
- テスト: ruff 成功、pytest 541 passed（#170 追加後）。
- PR: #171 / マージ: Squash `93f5795`


### #172 Adaptive Planning（実験結果の計画反映）

- 変更: `core/adaptive_planning.py`, `core/improvement_loop.py`, `core/gui_write.py`, `services/approval_flow.py`, `ryotaos/improvement_cli.py`, `tests/test_adaptive_planning.py`, `docs/improvement_loop.md`, `README.md`
- 内容: EVALUATED で結果が期待方向と一致した実験から、有効な学習計画の1日の学習時間を10%相当（1〜10分、上限180分）増やす調整案を `plan_adjustments` に生成する `improvement plan-adjust` を追加。変更前後計画を保存し、生成だけでは計画を変更しない。`improvement.plan.apply/reject` の Approval-first Write 経由のみで適用・拒否し、適用時は既存 `replan` で新リビジョンを作成して旧計画を superseded にする。
- 安全: 効果不明・期待と不一致・対応指標なし・上限到達は調整案を作らない。重複生成防止、適用時の計画再検証（変更されていれば再プレビュー要求）、二重実行防止、Dry-run 不変をテスト。因果関係の断定なし。
- テスト: ruff 成功、pytest 545 passed（#172 追加後）。
- PR: 作成予定


### #174 自然言語改善システム連携

- 変更: `skills/personal/improvement.py`, `skills/registry.py`, `core/improvement_loop.py`, `agents/main_agent.py`, `agents/natural_actions.py`, `agents/explain.py`, `services/gui_server.py`, `tests/test_nl_improvement.py`, `tests/test_improvement_e2e.py`, `docs/improvement_loop.md`, `docs/current_status.md`, `README.md`
- 内容: 読み取り専用 Skill `personal.improvement` を追加し、Main Agent から「今週の勉強どう？」「行動パターン」「先週と比較」「改善提案」「実験結果」「適応計画」を insights/behavior/proposals/experiments/experiment/plan_adjustments にルーティングする。自然言語の操作案として提案の採用・拒否、実験の開始・終了・評価、計画調整案の適用・拒否を構造化 payload に変換し、既存のプレビュー・承認・実行フローへ渡す。
- 安全: 操作案の作成ではDBを変更せず、スキーマ検証のみ行う。対象は明示IDまたは一意な候補から特定し、曖昧・対象なし・状態不正の場合は推測せず確認質問を返す。読み取り Skill は DB 未作成時にファイルを作らず、既存DBのハッシュ不変をテスト。実行は Approval-first Write 経由のみで、二重実行防止を確認。
- テスト: ruff 成功、pytest 556 passed（#174 追加後）。
- PR: #175 / マージ: Squash `9c41be3`


### #176 / #177 / #178 実利用検証ガイドと改善承認UI

- 変更: `ryotaos/agent_cli.py`, `services/approval_flow.py`, `services/gui_write_server.py`, `tests/test_main_agent.py`, `tests/test_approval_workflow.py`, `docs/improvement_real_use.md`, `docs/improvement_loop.md`, `docs/current_status.md`, `README.md`, `.gitignore`
- 内容: 実データを使った7日間の検証手順と、記録・確認・GUI承認フローを `docs/improvement_real_use.md` に整理。CLI `agent ask` の改善系出力を `explain_result` による日本語表示へ統一し、データ不足・根拠・実験結果の生JSON出力を解消。Approval Centerのモード表示とJSON `dry_run` を実際の起動モードに合わせ、改善操作のプレビューに対象タイトル・根拠・実験期間・計画変更前後を表示。実行ログの実行時JSONLをGit管理外にした。
- 安全: 実データのドメインDBは未作成のまま維持し、テストはすべて一時DBで実施。改善操作のプレビューは読み取り専用で、承認・実行時のみ書き込む。実データでの実証はデータ不足のため未実施であり、架空データで代替しない。
- テスト: ruff 成功、pytest 561 passed（#176〜#178 追加後）。
- PR: #179 / マージ: Squash `449253f`


### #161 Multi-Agent Company × Coding Agent 設計・レビュー連携

- 変更: `agents/agent_company.py`, `agents/coding_agent.py`, `core/coding_review.py`, `ryotaos/coding_cli.py`, `tests/test_agent_company.py`, `docs/multi_agent_coding.md`, `docs/multi_agent_review.md`, `docs/multi_agent_company.md`, `docs/current_status.md`, `README.md`
- 内容: 8役職（CEO/CTO/PM/Engineer/QA/Security/UI-UX/DevOps）の設計意見・リスク・代替案を決定論的に生成する `build_design_review` を追加。要件・キーワードから役職別の評価・懸念・代替案・承認要否を返し、Coding Agent の設計コンテキストへ変換する。`code design` を追加し、`code plan/agent/pr-plan` の `--design` で設計レビューを計画・コードレビュー・PR提案へ接続した。設計レビューが承認必須の場合は `plan.ready=False` とし apply を拒否する。
- 安全: 安全ルールを上書きする役職・引数を拒否し、安全ルール回避要求（承認なし・force push・自動マージ等）は採用せず `needs_user_approval` を返す。対象外（non-goal）の認証は判定信号から除外する。同一実行の8役職意見を独立検証として扱わない旨を `verification` メタデータ・CLI表示・PR提案本文へ明示する。LLM・外部 API・DB書き込みなし。
- テスト: ruff 成功、pytest 574 passed（#161 追加後）。
- PR: 作成予定


### #182 Multi-Agent Design Review E2E（React + FastAPI 筋トレ管理Webアプリ）

- 変更: `agents/agent_company.py`, `ryotaos/coding_cli.py`, `tests/test_multi_agent_design_e2e.py`, `docs/multi_agent_coding.md`, `docs/current_status.md`
- 内容: 8役職の設計レビューに `disagreements`（推奨判断・リスク評価の意見の相違）を追加し、Coding Agent の設計コンテキストへ含めた。CLI 表示にも意見の相違を追加。要求「ReactとFastAPIで筋トレ管理Webアプリを作って」で、要件整理・設計評価・実装方針・テスト観点・リスク評価・実行/配布確認・CEO統合・Coding Agent の実装計画作成までを E2E テストで検証した。
- 安全: 認証・本番公開を含む要求は `needs_user_approval` とし、`plan.ready=False`・警告表示で実行しない。E2E は一時リポジトリのみを使用し、既存データやワークスペースを変更しない。LLM・外部 API・DB書き込みなし。
- テスト: ruff 成功、pytest 577 passed（#182 追加後）。
- PR: 作成予定


### #184 ローカル LLM 役職レビュー（JSON Schema・timeout・安全フォールバック）

- 変更: `agents/llm_role_review.py`, `ryotaos/coding_cli.py`, `tests/test_llm_role_review.py`, `docs/local_llm_role_review.md`, `docs/multi_agent_coding.md`, `docs/current_status.md`, `README.md`
- 内容: 既存の Role Registry と Ollama Provider を再利用し、同一モデルで8役職を順次レビューする `run_llm_role_review` を追加。役職別 JSON Schema を生成してプロンプトへ埋め込み、`validate_opinion` で検証。モデル名・応答モデル名・実行時間・トークン指標を記録し、`code design --llm` で根拠・懸念・代替案を表示する。`--model`、`--max-roles`、`--timeout`、`--max-total-time` を追加。
- 安全: 有料 API へフォールバックせず、Ollama loopback Provider のみ使用。読み取り専用でファイル・DB・Gitを変更しない。不正 JSON・timeout・スキーマ違反・LLM 無効時は決定論的意見へフォールバックし理由を記録。決定論的承認必須を LLM が覆せず、LLM は承認必要性の追加のみ可能。`quality_gate.llm_used=false` を維持し、LLM の意見だけで品質ゲートを通過させない。
- モデル方針: M4/24GB では小規模モデル（`gemma2:2b`、`llama3.2:3b`、`qwen2.5-coder:7b`）から検証。既定は設定値で、自動ダウンロードは行わない。
- テスト: ruff 成功、pytest 587 passed（#184 追加後）。
- PR: 作成予定


### #186 Agent Control Center への Multi-Agent 設計レビュー可視化

- 変更: `services/gui_server.py`, `core/agent_control.py`, `tests/test_gui_server.py`, `tests/test_agent_control.py`, `docs/agent_control_center.md`, `docs/current_status.md`
- 内容: `/control` に Multi-Agent 設計レビューセクションを追加。タスク入力フォーム（`GET /control?task=...`）から決定論的レビューをオンデマンド表示し、8役職の評価・推奨・リスク・確信度・承認要否・根拠・懸念・代替案、意見の相違、最終判断、独立検証でない旨、承認待ち件数と Approval Center への導線を表示する。`coding_agent.jsonl` の最新テスト結果（コマンド・結果・終了コード）も表示する。
- 安全: 既存の読み取り専用 GUI・loopback 制限・CSP を維持。LLM・外部通信・書き込みなし。`build_design_review` を読み取り専用で呼び出すのみ。未入力時は案内を表示し、エラーにしない。認証・外部公開を含むタスクは「ユーザー承認が必要」と表示し、実行しない。
- テスト: ruff 成功、pytest 588 passed（#186 追加後）。
- PR: 作成予定


### #188 Multi-Agent Coding E2E（筋トレ管理Webアプリ）

- 変更: `services/web_app_generator.py`, `services/coding_e2e.py`, `ryotaos/coding_cli.py`, `tests/test_web_app_generator.py`, `tests/test_coding_e2e.py`, `docs/web_app_generator.md`, `docs/web_app_generator_e2e.md`, `docs/coding_agent_e2e.md`, `docs/current_status.md`, `README.md`
- 内容: Web App Generator に筋トレ管理テンプレート（`kind="fitness"`）を追加。React + Vite + TypeScript、FastAPI + SQLite（`/api/workouts` CRUD、`FITNESS_DB_PATH`）、backend/frontend テスト、loopback 限定 Docker Compose を生成する。`code e2e` がタスクから TODO / 筋トレ管理を自動判定し、筋トレ管理では 8 役職の設計レビュー、PM/CTO/Security/Engineer/QA/DevOps/CEO の実行結果、コードレビューを `<workspace>/reviews/multi_agent_workflow.json` に保存する E2E を実行する。`--skip-docker` を追加。
- 実機: `data/workspace/fitness-e2e-live` で `qwen2.5-coder:14b` / `--skip-docker` により completed。backend pytest 3 passed、frontend Vitest 2 passed、React build 成功、loopback で FastAPI 起動・SQLite CRUD（healthz/create/list/update/delete）成功、Agent completed（2 steps/fixes 0）、設計レビュー `approve_with_comments`（8 役職）、レビュー JSON 保存成功。Docker daemon は実行環境で利用できず skipped、`docker compose config -q` は成功。
- 安全: 専用の新規ワークスペースのみを使用し、既存 TODO テンプレート・既存ワークスペース・既存データを変更しない。外部公開・commit/push/PR/merge なし。秘密情報・`.env` は生成しない。
- テスト: ruff 成功、pytest 593 passed（#188 追加後）。
- PR: 作成予定


### #190 Agent Performance Evaluation（Coding Agent単独 vs Multi-Agent Review）

- 変更: `agents/local_coding_agent.py`, `services/agent_ab_evaluation.py`, `ryotaos/coding_cli.py`, `tests/test_agent_ab_evaluation.py`, `docs/agent_performance_evaluation.md`, `docs/current_status.md`, `README.md`
- 内容: Coding Agent の結果に `llm_calls` / `tokens_in` / `tokens_out` / `inference_ms` を記録するよう拡張。`run_ab_evaluation` と CLI `code ab-eval` を追加し、A（Coding Agent 単独）と B（Coding Agent + 決定論的 Multi-Agent 設計・コードレビュー）を、同じモデル・初回プロンプト・検証条件・別ワークスペースで評価する。テスト成功率、発見バグ数、セキュリティ指摘数、実装時間、推論時間、トークン使用量、修正回数を `data/workspace/<prefix>-ab-report.json` に保存する。B は `request_changes` かつ承認不要のときのみ指摘を渡した修正を最大1回実行し、承認必須時は自動修正しない。Web アプリ仕様では同じテンプレートを両方式に初期生成する。
- 実機: `ab-eval-live-2` で `qwen2.5-coder:14b` / FizzBuzz タスクを評価。A/B とも 1 passed（成功率 1.0）、fixes 0。B はレビューで非 Security 懸念 1 件を記録（bugs_found 0→1）、security_findings 0。実装時間 A 83620ms / B 74317ms、推論時間 A 83215ms / B 73914ms、トークン合計 A 8837 / B 8809（実行順 A→B のウォームアップ・キャッシュと LLM 非決定性の影響を受けるため時間は参考値）。レポート `data/workspace/ab-eval-live-2-ab-report.json` を保存。
- 安全: 別々の新規ワークスペースのみを使用し、既存データ・RyotaOS 本体を変更しない。ローカル Ollama のみで有料 API・外部送信なし。commit/push/PR/merge なし。Multi-Agent Review が有利と仮定せず総合判定をしない。
- テスト: ruff 成功、pytest 601 passed（#190 追加後）。
- PR: #191 / マージ: Squash `7537c02`


### #192 Autonomous Development Loop（安全な自動実行と高リスク承認ゲート）

- 変更: `core/gui_write.py`, `services/autonomous_development.py`, `ryotaos/coding_cli.py`, `tests/test_autonomous_development.py`, `docs/autonomous_development.md`, `docs/current_status.md`, `README.md`
- 内容: Issue / タスクから要件分析、新規 worktree・ブランチ作成、8役職の設計レビュー、Local Coding Agent 実装、テスト、コードレビュー、PR 提案、high リスク承認依頼までを `code auto` で実行する。承認依頼は `dev.autonomous.deliver`（risk high, 再認証必須）として既存の Approval-first Write 基盤に登録し、`code auto-approve --reauth` 後のワンタイムトークンでのみ commit / push / PR / CI / 条件付き Squash Merge を実行する。
- 安全: 既存プロジェクトを直接変更せず、専用 worktree と新規ブランチのみを使う。既存ブランチ・worktree・base 不在を拒否。設計・コードレビューが承認を要求した場合、テスト失敗、レビュー要修正、CI 失敗・タイムアウト、merge 不許可では配信・merge しない。トークンは原子的に消費して二重実行を拒否。有料 API・外部送信なし。
- テスト: ruff 成功、pytest 610 passed（#192 追加後）。
- PR: #193 / マージ: Squash `473ceb1`


### #194 Agent Control Center 拡張（自律開発タスク・レビュー・承認可視化）

- 変更: `core/agent_control.py`, `services/gui_server.py`, `tests/test_autonomous_control.py`, `docs/agent_control_center.md`, `docs/current_status.md`, `README.md`
- 内容: `autonomous_development.jsonl` と `gui_operations.db` を読み取り専用で集約し、Control Center に実行中・承認待ちの自律開発タスク、タスク履歴、設計/コードレビュー判定、意見の相違観点、レビュー/Security 指摘、テスト結果、修正・重複回数、工程別時間、トークン使用量、merge 許可、high リスク承認状態を追加。モデル使用状況にトークン input/output/合計と推論平均時間を追加し、承認待ち操作に `risk=high` / 自律開発フラグを表示する。
- 安全: `/control` は読み取り専用を維持し、存在しないログ・DBを作成しない。loopback 制限・Host 制限・CSP を維持。承認・実行・停止は行わず、既存の Approval Center / `code auto-approve` に委ねる。
- テスト: ruff 成功、pytest 613 passed（#194 追加後）。
- PR: #195 / マージ: Squash `eac4213`


### #197 Agent Benchmark（8課題・独立ワークスペース・再現可能な指標）

- 変更: `services/agent_benchmark.py`, `ryotaos/coding_cli.py`, `tests/test_agent_benchmark.py`, `docs/agent_benchmark.md`, `docs/current_status.md`, `README.md`
- 内容: `code benchmark` を追加し、8課題（Pythonバグ修正、pytest失敗調査、FastAPIエンドポイント、SQLite CRUD、Reactコンポーネント、TypeScript型修正、筋トレ管理Webアプリ生成、リファクタリング）を固定プロンプト・上限値・独立ワークスペース・独立 hidden pytest で実行する。条件（モデル、全プロンプト、実行順、依存プロファイル、Python/プラットフォーム）、各課題と全体の成功率、テスト pass/fail/error、修正回数、実行/推論/検証時間、トークン、RSSメモリ、セキュリティ違反を `data/benchmark/<prefix>-report.json` に保存する。`--list` / `--cases` / `--json` / `--max-steps` / `--max-fixes` / `--timeout` に対応。
- 安全: 既存の非空ワークスペースと既存レポートを拒否し、既存プロジェクトを変更しない。ローカル Ollama と Web App Generator のみ使用し、有料 API・外部送信・commit/push/PR/merge なし。検証は stdlib + pytest のみで、FastAPI は依存なし shim、React/TypeScript は静的仕様チェック、Web アプリは生成物検証とする。検出した秘密情報値はレポートに含めない。
- テスト: ruff 成功、pytest 619 passed（#197 追加後）。
- PR: #198（Squashマージ済み `bdd5fc3`）


### #199 Failure Learning（失敗分類と次回実行への安全な対策適用）

- 変更: `services/failure_learning.py`, `agents/local_coding_agent.py`, `services/autonomous_development.py`, `ryotaos/coding_cli.py`, `tests/test_failure_learning.py`, `docs/failure_learning.md`, `docs/current_status.md`, `README.md`
- 内容: Coding Agent の失敗を9分類（security_rejected / timeout / llm_error / fix_limit / test_failure / tool_error / max_steps / requirement_unclear / other）し、秘密情報をサニタイズして `data/logs/failure_learning.jsonl` に保存する。次回実行時は同一タスク種別の失敗履歴から上位2分類の固定ガイダンスのみを system message に追加し、`failure_category` / `failure_learning_applied` を結果とログへ記録する。`code failures` で集計・最近の失敗・`--task` の適用予定対策を確認できる。`code agent` と `code auto` は自動適用、benchmark / ab-eval / e2e は固定条件のため適用しない。
- 安全: 過去の生のタスク文・エラー文・Tool 引数はプロンプトへ再利用せず、固定ガイダンスのみを渡す（`weakens_rules=false` / `raw_content_excluded=true`）。秘密情報は `[REDACTED]` に置換し、ファイル内容は保存しない。安全ルール・権限・承認ゲート・ワークスペース制限は変更しない。学習ログの読み書き失敗で Agent 実行を壊さない。
- テスト: ruff 成功、pytest 626 passed（#199 追加後）。
- PR: #200（Squashマージ済み `51ce7ad`）


### #201 Dynamic Team Selection（タスク種別・難易度・リスクに応じた役職選択と理由記録）

- 変更: `services/team_selection.py`, `agents/agent_company.py`, `services/autonomous_development.py`, `ryotaos/coding_cli.py`, `tests/test_team_selection.py`, `docs/team_selection.md`, `docs/current_status.md`, `README.md`
- 内容: タスク種別（11種）・難易度（low/medium/high）・リスク（low/medium/high）をキーワードと件数・長さ・ファイル数・テスト失敗から決定論的に判定し、既存 Role Registry の8役職からチームを選択する。必須は PM / Software Engineer / QA の3役職で、CTO / Security / UI-UX / DevOps / CEO を条件付きで追加する。選択理由・除外理由・判定シグナル・高リスク承認要否・独立検証でない旨を返し、`build_design_review` と `coding_context`、`code auto` のレポート要約へ記録する。`code team` で単体表示、`code design --llm --team` で選択役職のみの LLM レビューに対応。
- 安全: 既存 Role Registry の役職のみを選択し、未登録役職・安全ルールを上書きできる役職を拒否する。`safety_rules_relaxed=false` / `can_override_safety=false` を常に記録し、高リスク判定は承認ゲートを追加する方向にのみ働く。LLM・有料 API・外部送信・DB 書き込みなし。既存の8役職設計意見は互換性のため維持する。
- テスト: ruff 成功、pytest 634 passed（#201 追加後）。
- PR: #202（Squashマージ済み `b272765`）


### #203 Web App Generator 強化（複数ページ・CRUD・検証・成長グラフ・起動確認）

- 変更: `services/web_app_generator.py`, `tests/test_web_app_generator.py`, `docs/web_app_generator.md`, `docs/web_app_generator_e2e.md`, `docs/current_status.md`, `README.md`
- 内容: 筋トレ管理テンプレートを強化し、記録 / 履歴 / 分析の複数ページ、記録の作成・編集・削除、履歴検索、クライアント/サーバー双方のフォームバリデーション、種目別の最大重量/ボリューム集計、依存なし SVG 成長グラフ、`/api/workouts/progress`、`analytics.test.ts`、README のローカル起動確認手順を追加した。既存の backend pytest / frontend Vitest / TypeScript build / Docker Compose / loopback 制約は維持する。
- 実機: 一時ワークスペースへ生成し、既存 node_modules と backend venv を再利用して backend pytest 4 passed、frontend Vitest 4 passed、`tsc --noEmit` 成功、`vite build` 成功を確認。`code e2e` の Coding Agent 自動修正（最大2回）とローカル起動/Docker Compose 検証は既存フローを維持。
- 安全: 生成物は指定ワークスペース内に閉じ、既存ファイルは `--force` なしで拒否する。秘密情報・`.env` を生成せず、外部公開・有料 API・commit/push なし。Compose は 127.0.0.1 のみ公開する。
- テスト: ruff 成功、pytest 636 passed（#203 追加後）。
- PR: 作成予定



### #205 Failure Learning拡張（追加5分類と安全なガイダンス）

- 変更: `services/failure_learning.py`, `tests/test_failure_learning.py`, `docs/failure_learning.md`
- 内容: repeated_operation / invalid_code / file_path_error / git_error / context_insufficient を追加し、Tool Calling失敗・同一操作の繰り返し・テスト失敗・不正コード・パス誤り・Git失敗・タイムアウト・コンテキスト不足を明示的に分類できるようにした。Git操作は読み取り中心・承認なしのcommit/push/PR/merge禁止をガイダンス化し、セキュリティ拒否を最優先で維持する。
- 安全: 固定ガイダンスのみを次回プロンプトへ追加し、生のタスク・エラー・Tool引数は再利用せず、秘密情報は `[REDACTED]` に置換する。安全ルール・権限・承認は緩和しない。
- テスト: ruff 成功、`tests/test_failure_learning.py` 7 passed、全体637 passedへ。
- PR: #206（マージ済み `0024576`）


### #207 Dynamic Team Selection改善（最小十分な役職例へ整合）

- 変更: `services/team_selection.py`, `tests/test_team_selection.py`, `docs/team_selection.md`
- 内容: 必須役職を Engineer+QA に整理し、小規模修正は2役職、通常開発は PM+CTO+Engineer+QA、認証・DB・セキュリティは CTO+Security+Engineer+QA+DevOps を基本形とした。CEO は高難易度・Webアプリ案件に限定し、不要な全8役職呼び出しを削減した。選択理由・除外理由・高リスク承認・安全不変条件は維持する。
- テスト: ruff 成功、team_selection / autonomous_development / agent_company 31 passed、全体637 passedへ。
- PR: #208（マージ済み `bb2c45d`）


### #209 Web App Generator改善（要件から画面構成生成・自動修正レポート）

- 変更: `services/web_app_generator.py`, `services/coding_e2e.py`, `tests/test_web_app_generator.py`, `tests/test_coding_e2e.py`, `docs/web_app_generator.md`, `docs/coding_agent_e2e.md`
- 内容: 仕様のキーワードからページ・セクション・一致要件・生成機能を決定論的に生成する `build_screen_plan` を追加し、`WebAppResult.screen_plan` と README に記録した。筋トレ管理は記録/履歴/分析の3ページと成長グラフ・SQLite保存等を要件として検出する。`code e2e` レポートに `auto_fix`（有効/無効、最大2回、status、fixes、workspace_only=true、safety_rules_relaxed=false）を追加した。
- 安全: 生成物は専用ワークスペースに閉じ、既存ファイルは `--force` なしで拒否する。秘密情報・`.env` を生成せず、自動修正はワークスペース内の backend のみ・最大2回で安全ルールを緩和しない。
- テスト: ruff 成功、pytest 637 passed（#209 追加後）。
- PR: #210（Squashマージ済み `44e6be4`）


### #214 Coding Agent Auto-fix検証（最大3回・実測カウンタ）

- 変更: `services/coding_e2e.py`, `tests/test_coding_e2e.py`, `docs/coding_agent_e2e.md`, `docs/web_app_generator.md`, `docs/web_app_generator_e2e.md`, `README.md`
- 内容: e2e の自動修正上限を最大3回へ統一し、`auto_fix` に失敗検出（`failure_detected`）、エラー内容取得（`error_retrieved`）、修正適用（`fix_applied`）、再テスト回数（`retest_count`）、修正成功/未修正件数（`fixed_count` / `unfixed_count`）、重複Tool呼び出し防止数（`duplicate_calls_prevented`）を追加した。既存 LocalCodingAgent の最大3回停止・重複呼び出し防止テストを維持する。
- 安全: 自動修正はワークスペース内のみ、安全ルール緩和なし。`workspace_only=true` / `safety_rules_relaxed=false` を維持。
- テスト: ruff 成功、`tests/test_coding_e2e.py` / `tests/test_local_coding_agent.py` 19 passed。


### #216 Agent Performance Dashboard（Benchmark実測・Multi-Agent Review比較）

- 変更: `core/agent_control.py`, `services/gui_server.py`, `tests/test_agent_control.py`, `tests/test_gui_server.py`, `docs/agent_control_center.md`, `docs/current_status.md`, `README.md`
- 内容: `control_center` に `data/benchmark/*-report.json` と `data/workspace/*-ab-report.json` の読み取り専用集約を追加し、`/control` に最新Benchmarkカード、レポート一覧、モデル・タスク別結果、失敗分類、A/B評価履歴、最新A/B指標比較（差分 B-A）を表示する。
- 安全: 存在しないファイル・DBを作成せず、破損JSONはスキップ。HTMLは既存エスケープ経由で出力し、ループバック・CSP・読み取り専用を維持する。
- テスト: ruff 成功、`tests/test_agent_control.py` / `tests/test_gui_server.py` 16 passed。


### #218 GUI App Builder（自然言語生成・画面構成・検証状態確認）

- 変更: `services/gui_builder.py`（新規）, `services/gui_server.py`, `tests/test_gui_builder.py`（新規）, `tests/test_gui_server.py`, `docs/gui_app_builder.md`（新規）, `docs/current_status.md`, `README.md`
- 内容: `/builder` に自然言語要件・タイトル・ワークスペース名のフォームを追加し、専用ワークスペースへ TODO/筋トレ管理アプリを生成する。画面構成、生成ファイル、テスト結果、auto-fix履歴、起動状態、エラー、承認待ちを表示し、最新レポートを `data/builder/*-builder-report.json` に保存して GET で再表示する。
- 安全: 既存ワークスペースは上書きせず、パス区切りは slugify で除去。POST は `/builder` のみ、Host/Origin は loopback 限定、本文16KB上限、HTMLエスケープを維持。commit/push・外部公開なし。
- テスト: ruff 成功、`tests/test_gui_builder.py` / `tests/test_gui_server.py` 14 passed。

### #121 Multi-Agent Meeting Orchestrator（必要役職選択・会議進行・CEO統合・上限停止）

- 変更: `agents/meeting.py`（新規）, `agents/agent_company.py`, `ryotaos/coding_cli.py`, `tests/test_meeting.py`（新規）, `docs/meeting_orchestrator.md`（新規）, `docs/multi_agent_company.md`, `docs/current_status.md`, `README.md`
- 内容: `code meeting` を追加し、動的チーム選択で必要な役職だけを選び、要件定義→技術設計→UI/UX→リスク評価→実装計画→テスト計画→CI/運用→CEO 統合の会議を決定論的に進行する。各役職の検証済み意見・懸念・代替案・根拠、意見の相違、最終決定、実行計画案を返し、省略役職と理由を記録する。出力は `validate_meeting` でスキーマと安全不変条件を検証する。
- 安全: 会議は読み取り専用で LLM・外部送信・DB/ログ/ファイル変更を行わない。CEO を含むどの役職も安全ルールを無効化できず、`overrides` を拒否する。実行計画と最終決定は常に実行不可・未承認。役職数・呼び出し数・時間上限の超過、認証/秘密情報/削除/安全ルール回避などの高リスク判定では実行せず停止し、ユーザー承認を要求する。
- テスト: ruff 成功、`tests/test_meeting.py` / `tests/test_agent_company.py` 36 passed、全体 669 passed。
- PR: 作成予定


### 2026-12-20 Coding Agent 実行品質改善（Tool Protocol / Completion Verification / Contract / Step Budget / Unseen Evaluation）

- 変更: `core/completion_verification.py`（新規）, `core/step_budget.py`（新規）, `core/api_contract.py`, `agents/local_coding_agent.py`, `services/agent_benchmark.py`, `services/agent_unseen_benchmark.py`（新規）, `ryotaos/coding_cli.py`, テスト群, `docs/execution_quality.md`（新規）
- 内容: `final` Tool 誤用・未登録呼び出し・完了条件未達を独立検証する実行制御を追加した。`final` を終了応答へ正規化し、同一未登録呼び出しの再実行を防止。完了時に差分・必須ファイル・テスト成功・公開受け入れ条件・API互換・既存テスト不変を検証し、未達なら `completion_rejections` を記録して続行する。公開 API の例外型契約を AST 比較へ追加。残りステップのチェックポイント・再計画イベント・進捗要約による履歴圧縮を追加した。既存 Benchmark v2 とは別に未見 holdout 4課題（`--suite unseen`）を追加し、改善前後比較用の指標をレポートへ記録する。
- 安全: ローカル Ollama と独立ワークスペースのみ。既存テスト・秘密情報・外部パス・任意シェルの制限を維持し、完了検証はファイル内容や秘密情報を出力しない。有料 API・外部公開・既存レポート変更なし。
- テスト: ruff 成功、`tests/test_completion_verification.py` / `tests/test_agent_unseen_benchmark.py` / `tests/test_local_coding_agent.py` / `tests/test_api_contract.py` 38 passed、全体 713 passed（既存の日付依存 `tests/test_study_cli.py::test_study_exam_json` 1件のみ失敗、本変更と無関係）。
- PR: 作成予定


### 2026-12-21 #241 Coding Agent Execution Trace System

- 変更: `core/execution_trace.py`（新規）, `agents/local_coding_agent.py`, `core/agent_control.py`, `services/gui_server.py`, `ryotaos/agent_cli.py`, `tests/test_agent_execution_trace.py`（新規）, `docs/execution_trace.md`（新規）, `docs/agent_control_center.md`, `docs/execution_quality.md`, `docs/current_status.md`, `README.md`
- 内容: 1 実行ごとに uuid4 ベースの一意な `trace_id` を付与し、`TASK_STARTED` / `TOOL_CALLED` / `TOOL_COMPLETED` / `FILE_CHANGED` / `TEST_COMPLETED` / `AUTO_FIX_ATTEMPTED` / `STEP_LIMIT_REACHED` / `COMPLETION_VERIFIED` / `TASK_COMPLETED` / `TASK_FAILED` を `data/logs/execution_traces.jsonl` へ記録する。`control_center` に `execution_traces` / `execution_trace_models` / `execution_trace_meta` を追加し、`/control` と `agent control` で trace 一覧、最新タイムライン、モデル使用量、失敗原因、Security、完了判定を読み取り専用表示する。
- 安全: イベントごとの allowlist のみ保存し、Tool の生出力・ファイル本文・プロンプト/応答本文・API キー・パスワード・秘密情報・絶対パスを保存しない。ワークスペースと絶対パスはハッシュ化し、読み取り時にも allowlist と秘密情報サニタイズを再適用する。破損 JSON・未知イベント・不正時刻はスキップし、存在しないログ・DB・ディレクトリを作成しない。GUI は既存のエスケープと loopback 制限を維持する。
- テスト: ruff 成功、`pytest` 724 passed（`tests/test_agent_execution_trace.py` 10 件追加。正常・Tool 失敗・不正 Tool・Auto-fix 失敗・max_steps・完了未達・同時実行・同一Agent再実行・破損ログ・秘密情報混入防止・DB未作成を確認）。
- PR: 作成予定


### 2026-12-23 Approval-first GUI Write ドメイン書き込み・永続ログイン

- 変更: `core/gui_write.py`, `services/approval_flow.py`, `services/gui_write_server.py`, `ryotaos/gui_cli.py`, `tests/test_approval_workflow.py`, `tests/test_gui_cli.py`, `tests/test_gui_write.py`, `docs/approval_first_gui_write_review.md`, `README.md`, `docs/current_status.md`
- 内容: `gui --enable-domain-write` を追加し、学習記録・学習TODO・学習計画・筋トレ種目/セット・就活TODO・知識ソース・Focus 操作をプレビュー→承認→一回限りトークン実行でドメインDBへ反映できるようにした。`/write/personal` フォームと操作別プレビュー、実行結果表示を追加。ログイン後は HttpOnly / SameSite=Strict の永続 Cookie を最大30日保持し、ブラウザ再起動・サーバー再起動後も自動ログインできる（HTTPS では Secure を付与）。
- 安全: 書き込みモードは loopback 限定・同時指定不可・既定無効。承認なしの書き込みや他モード操作は拒否し、監査ハッシュチェーンを維持する。永続セッションもハッシュ保存・失効・ログアウト削除・固定化対策を維持する。
- テスト: ruff 成功、pytest 789 passed。ドメイン書き込みの各操作、永続ログインの自動復帰/再起動/期限切れ/ログアウト、CLI フラグ排他を確認。
- PR: #268（Squash Merge `62a9e94`）


### 2026-12-24 PWA オフライン案内・Service Worker CSP・読み取り専用表示

- 変更: `services/gui_server.py`, `core/ios_readiness.py`, `tests/test_pwa.py`, `docs/pwa_iphone.md`, `README.md`, `docs/current_status.md`
- 内容: `/sw.js` レスポンスのみ `default-src 'none'; connect-src 'self'` の CSP を返し、Safari で Service Worker の同一オリジン取得が CSP によりブロックされる問題を修正した。既存の Service Worker オフライン案内（#264）はキャッシュせずナビゲーション GET のみを扱う方針を維持し、readiness の安全方針表示を最新の書き込みフラグとオフライン案内に合わせて更新した。
- 安全: オフライン案内は個人データを含まずキャッシュしない。ページの CSP は `default-src 'none'` を維持し、Service Worker 用の例外は `/sw.js` のみ。loopback / Host 制限・認証方式・公開設定は変更しない。
- テスト: ruff 成功、pytest 全件成功（789 passed）。`/sw.js` の CSP、通常ページに `connect-src` が無いこと、Service Worker の非キャッシュを確認。


### 2026-12-25 大学Organizer P2 承認付き移動

- 変更: `services/university_move.py`（新規）, `core/gui_write.py`, `services/approval_flow.py`, `services/gui_write_server.py`, `ryotaos/university_cli.py`, `ryotaos/gui_cli.py`, `tests/test_university_move.py`（新規）, `tests/test_gui_cli.py`, `docs/university_organization.md`, `docs/current_status.md`, `README.md`
- 内容: `university.move` を高リスク操作として Approval-first Write に登録し、`university move`（読み取り専用プレビュー）→ `university move-request`（確認フレーズ付き依頼）→ `university move-approve --confirm-phrase ... --reauth --confirm`（承認・実行）を追加した。GUI は `--enable-university-write` と `/write/university` で同じフローを提供する。`action=move` のみを対象とし、`review` / `skip_duplicate` は実行しない。実行時は計画指紋・ソースの存在/サイズ/SHA-256・移動先の不在/シンボリックリンク不在を再検証し、同名上書き禁止の排他的移動を行う。途中失敗時は移動済みファイルを逆順にロールバックし、`data_root/university_organization/move_journal.jsonl` に記録する。成功後は manifest / duplicates / plan を再生成する。
- 安全: 実移動は loopback 限定の明示フラグ + 再認証 + 確認フレーズ + ワンタイムトークン + 高リスク承認後のみ。Dry-run・承認のみ・他書き込みモードでは実ファイルを変更しない。計画変更・内容変更・移動先衝突は実行せず FAILED にする。Watcher 自動移動は無効のまま。
- テスト: ruff 成功、`tests/test_university_move.py` 15 passed / `tests/test_gui_cli.py` 追加。プレビュー非変更、承認・トークン再利用拒否、期限切れトークン拒否、同時実行の二重実行防止、Dry-run、計画変更・衝突検出、他モード拒否、途中失敗ロールバック、CLI/GUI 連携を確認。
- PR: 作成予定

### 2026-12-31 #276 SQLite Backup & Recovery

- 変更: `core/backup.py`（新規）, `ryotaos/backup_cli.py`（新規）, `ryotaos/cli.py`, `tests/test_backup.py`（新規）, `tests/test_backup_cli.py`（新規）, `docs/backup_recovery.md`（新規）, `README.md`, `docs/user_manual.md`, `docs/current_status.md`, `tests/test_self_improvement.py`
- 内容: SQLite Online Backup API による DB バックアップ、`PRAGMA integrity_check` と SHA-256、`manifest.json` と `history.jsonl`、`list` / `history` / `verify` / `restore-test` / `restore` / `restore-files` / `prune` を実装した。既知 DB と `data_root` 直下の追加 `*.db` を取得し、存在しない DB は記録のみ、0 行 DB も取得する。`restore` は既定で dry-run、既存上書きには `--replace` と `--confirm` を要求し、実行前に `pre-restore` バックアップを自動作成する。複数 DB の原子的置換に失敗した場合は置換済み DB と退避した WAL/SHM をロールバックする。`--include-files` は opt-in で、シンボリックリンクとバックアップ領域自身を拒否する。
- 安全: バックアップはローカルのみで外部送信・暗号化・自動定期実行は行わない。バックアップディレクトリは `0700`、ファイルは `0600` を目指す。manifest 改ざん・欠損・破損を検出し、検証失敗時は復元しない。既存 DB の無承認上書きを防ぎ、`prune` は `--apply` 必須。既存の実データ・設定・他機能の挙動は変更しない。既存の日付依存テスト1件のみ、実行日基準の日時にしてCIを安定化した。
- テスト: ruff 成功、`tests/test_backup.py` / `tests/test_backup_cli.py` 21 passed、全体 838 passed。作成・空 DB・追加 DB・WAL 非同梱・改ざん/欠損/履歴不一致検出・dry-run 非変更・上書き拒否・`pre-restore`・ロールバック・ファイル復元・シンボリックリンク脱出拒否・prune・権限・CLI を確認。
- PR: 作成予定
