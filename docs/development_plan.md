# RyotaOS 開発計画

最終更新: 2026-12-15
前提: `docs/current_status.md` の調査結果

## 1. 基本方針

- 巨大な単一 Agent にしない。Agent / Skill / Service / Orchestrator / Memory を分離する。
- 1 Skill = 1 責務。既存 Skill を再利用する。
- 決定論的に解ける処理に AI を使わない。外部 LLM は明示的な opt-in とする。
- 既存データを削除・上書きしない。危険な処理は dry-run と承認を必須にする。
- Issue → Branch → Test → Implementation → PR の順で進める。main マージは承認後。
- 各機能は CLI と Python API の両方から使えるようにする。

## 2. Architecture 方針

```
CLI / Agent
    ↓
Skill Registry（メタデータ + 実行 + 結果）
    ↓
Skills（独立モジュール）
    ↓
Core（設定・状態・ログ） / Services（監視・Pipeline）
    ↓
SQLite / Files / External Tools
```

### Skill 契約（最小）

- `SkillSpec`: `name`, `version`, `description`, `capabilities`, `risk_level`
- `run(payload: dict, context: SkillContext) -> SkillResult`
- `SkillResult`: `status`, `outputs`, `warnings`, `errors`, `duration_ms`, `trace_id`
- 入力検証、例外の構造化、既存出力の保護、再実行の冪等性を各 Skill が明示する。
- 生のシェル文字列を組み立てない。パスは `pathlib`、外部コマンドは引数リスト。

既存 Skill（音声化・文字起こし・科目判定）は壊さず、必要になった時点で
`SKILL_SPEC` と `run()` を追加する。全面改修はしない。

## 3. 優先順位

評価基準:

1. 日常生活での実用価値
2. 既存機能との連携効果
3. 実装コスト
4. 将来の拡張性
5. テスト容易性
6. 安全性

| 順位 | 機能 | 理由 | 依存 |
|---|---|---|---|
| 1 | Skill 共通インターフェース | 以降の全 Skill と Agent の土台。小さい | なし |
| 2 | Lecture Summarizer | 文字起こし資産を即座に学習価値へ変換。外部 API 不要で実装可能 | #1 |
| 3 | Markdown Note Generator | 要約と文字起こしを科目ノートへ。Obsidian/検索の入口 | #2 |
| 4 | Learning Progress Tracker | 学習時間・ページ・完了を永続化。計画機能の土台 | なし |
| 5 | Study Planner | 試験日から逆算、今日のページ提案、繰越 | #4 |
| 6 | Anki Generator | 要約/ノートから復習カード。学習ループを閉じる | #2, #3 |
| 7 | Study Analytics | 記録・計画・試験から期間別の学習量と遅れを可視化 | #4, #5, #6 |
| 8 | Planning System | TODO・日次/週次レビュー。全領域を横断 | #4 |
| 9 | Fitness System | 記録と漸進的負荷。独立して実装可能 | なし |
| 10 | Career System | 応募・選考管理。個人情報保護が重要 | なし |
| 11 | Main Agent | Skill Registry を使う自然言語ルーティング | #1〜#10 |
| 12 | Coding Agent | Issue から PR。承認フローが前提 | #11 |
| 13 | GUI / Docker / 配布 | 安定後に着手 | 全体 |

## 4. 直近の Issue 分割

### #24 現状整理と開発計画（この文書）

- 実装状況、制約、優先順位、安全ルールを文書化する。

### #26 Skill 共通インターフェース + Registry

- `core/skill.py`, `core/registry.py`, `skills/registry.py`
- `SkillSpec`, `SkillResult`, `SkillContext`, `@skill` デコレータ
- Registry の登録・一覧・実行（例外を構造化）
- CLI `skills specs` で Agent が発見できる一覧を表示
- 既存 `skills list` は互換維持

### #27 Lecture Summarizer

- 入力: 時刻付き文字起こし TXT
- 出力: `notes/<stem>.summary.json` と `.summary.md`
- 方式: ローカル決定論（重要文抽出、キーワード、タイムスタンプ、アウトライン）
- 外部 API 不使用。LLM backend は将来の差し替え点として設計
- `--force` なしで既存要約を上書きしない。空・不正入力は失敗

### #28 Markdown Note Generator

- 入力: 文字起こし TXT（+ 任意で要約 JSON）
- 出力: `notes/<stem>.md`（概要、要点、キーワード、全文折りたたみ）
- 要約がなくてもノートを生成できる。ファイル単位で連携し、コード依存を避ける
- 既存ノートは `--force` なしで上書きしない

### #29 Learning Progress Tracker（実装済み）

- `study_sessions`（科目、日付、教材、開始/終了ページ、分、メモ）
- `tasks`（科目、内容、期限、状態、繰越）
- `exams`（科目、日付、範囲）
- CLI: `study log`, `study status`, `study tasks`, `study exam`
- 既存 `data/jobs.db` とは別テーブルまたは別 DB。バックアップ方針を決める

### #30 Study Planner（実装済み）

- 入力: 科目、教材、開始/終了ページ、試験日、可処分時間、難易度、進捗
- 出力: 日別ページ範囲、所要時間、復習日、未達繰越
- 「今日は p98-p100」を今日のタスクへ登録
- 計画変更履歴を保存し、元計画を失わない
- CLI: `study plan create/show/today/replan/list`
- 実装: `core/study_plan.py`（決定論）、`skills/university/study_planner.py`、`study_plans` テーブル

### #31 Anki Generator（実装済み）

- 要約の要点から Q/A または cloze を生成
- CSV/TSV 出力。Anki への自動書き込みは行わない
- 元ノート・タイムスタンプへ参照を残す
- 実装: `skills/university/anki_generator.py`、`university.anki` Skill、TSV 4列

### #46 Study Analytics（実装済み）

- 入力: 期間、科目、基準日
- 出力: 期間合計、科目別、学習日数、連続学習日数、タスクの期限切れ/今日/今後7日、試験と計画不足、推奨アクション
- DB は読み取りのみ。スキーマ変更なし
- 意味理解に基づく苦手判定は行わず、記録不足を警告として扱う
- 実装: `core/study_analytics.py`、`skills/university/study_analytics.py`、`study analytics`、`university.analytics` Skill

### #49 Planning System（実装済み）

- 入力: 今日/今後7日の予定、優先度、見積時間、日ごとの学習可能時間、期限切れタスク
- 出力: 日別 TODO、未配置タスク、試験までの残り、繰越結果、日次/週次レビュー
- 優先順位: 期限切れ → 今日 → 今後。同じ区分では `high` / `normal` / `low`、期限、作成順
- 繰越: 翌日以降へ最大 3 件/日、合計 10 件。移動履歴を `task_moves` に保存
- 日次/週次レビュー: 実績・完了・未完了・明日の候補・推奨アクションを保存。Analytics を再利用
- DB: `tasks` に `priority` / `estimated_minutes`、`planning_capacity` / `planning_reviews` / `task_moves` を追加（v3）
- CLI: `planning today/week/task/capacity/carry/review`
- Skill: `university.planning`（`replan` は既存 `study_planner`、`analytics` は `study_analytics` へ委譲）
- 計画変更は revision と `task_moves` で履歴を残し、既存データを削除しない

### #52 Fitness System（実装済み）

- 入力: 種目、日付、セット、重量、回数、RPE、体重、体脂肪率、睡眠、疲労
- 出力: 期間別サマリ（セッション・セット・レップ・ボリューム・部位別）、体重変化、漸進的負荷の目安
- 漸進的負荷: 前回 8 回以上 → 上半身 +2.5kg / 脚 +5kg、8 回未満 → 同じ重量で回数 +1、自重 → 回数 +1、RPE 9 以上 → 据え置き
- 安全: 高 RPE・疲労度 8 以上・連続 6 日以上で休養を促す警告。断定・医療的助言はしない
- DB: `data/fitness.db` を新設（`jobs.db` / `study.db` と分離、`user_version` 1）。追記のみで上書きしない
- CLI: `fitness exercise/log/sets/body/wellness/status/suggest`
- Skill: `health.fitness`（ローカル決定論、外部 API 不使用）
- 未実装: カロリー・タンパク質、増量/減量計画、BIG3 推定、停滞分析、グラフ、疲労管理の高度化

### #55 Career System（実装済み）

- 入力: 企業情報、応募、選考ステータス、ES期限、面接日程、質問・逆質問、企業研究メモ、応募ごとのTODO
- 出力: 応募一覧、選考履歴、期限一覧、期間別サマリ（ステータス別・面接・TODO・停滞応募・警告・推奨）
- ステータス: `INTERESTED` / `APPLIED` / `DOCUMENT_SCREENING` / `APTITUDE_TEST` / `INTERVIEW` / `OFFER` / `REJECTED` / `WITHDRAWN`
- 履歴: 初回登録と変更を `status_events` に保存。既存データは削除しない
- 重複防止: 企業は正規化名、応募は企業×職種で一意
- 日時: Asia/Tokyo。面接日時は `+09:00` の ISO 8601 で保存
- DB: `data/career.db` を新設（`jobs.db` / `study.db` / `fitness.db` と分離、`user_version` 1）
- CLI: `career company/applications/interview/question/task/deadlines/summary`
- Skill: `career.applications`（企業・応募・選考・TODO）、`career.interviews`（面接・質問）、`career.analytics`（期限・集計）
- 個人情報: ローカルのみ。外部 API 送信なし
- Planning 連携: TODOは `due_on` / `priority` / `estimated_minutes` を持ち、`--json` で参照可能。DB間の自動書き込みはしない
- 未実装: ES本文管理、自己分析・ガクチカ・志望動機の下書き、OB/OG履歴、SPI/Webテスト計画、業界研究、カレンダー連携

### #58 Main Agent Integration（実装済み）

- 入力: 自然言語（日本語/英語のキーワード、日付、時間、回数、重量、引用名）
- 出力: 意図、対象 Skill、payload、確認質問、実行結果
- 方式: `agents/main_agent.py` の決定論的ルーター。外部API・LLMなし
- 読み取り: 即時実行。書き込み: `--execute` による明示承認
- スロット不足: 実行せず確認質問。不明意図: 対応例を返す
- CLI: `agent ask/route/intents`
- 対象: 学習記録・分析・進捗、日次/週次計画・レビュー・繰越、筋トレ記録・目安・状況・種目、就活の期限・状況・面接・企業・応募・TODO
- 安全: 削除・外部送信・任意シェル実行なし。Skill Registry の登録済み Skill のみ実行
- 未実装: 複数ステップのタスク分解、長期記憶、LLM意図判定、承認UI、GUIからの書き込み

### #61 Knowledge Management（実装済み）

- 入力: ローカルの Markdown / テキスト / PDF、手入力の本文、タグ、種別、著者、URL
- 出力: 一覧、詳細、全文検索、タグ一覧、統計、Obsidian 向け Markdown、取り込み結果
- DB: `data/knowledge.db` を新設（`jobs.db` / `study.db` / `fitness.db` / `career.db` と分離、`user_version` 1）
- 要約: ローカル抽出的・決定論的。外部API・LLMなし
- 検索: FTS5 trigram + 短語の LIKE フォールバック。タグ・種別フィルタ
- 取り込み: `.md` / `.markdown` / `.txt` / `.pdf`。PDF は `pdftotext` がある場合のみ
- 重複防止: 本文 SHA-256。既存データは削除しない
- 書き出し: YAML frontmatter 付き Markdown。指定ディレクトリのみ、vault 自動同期なし
- CLI: `knowledge add/import/list/search/show/edit/tag/tags/stats/export`
- Skill: `knowledge.base`。Main Agent から検索・一覧・統計へルーティング
- 個人データ: ローカルのみ。URL/YouTube の自動取得・外部送信なし
- 未実装: YouTube/URL 自動取得、外部LLM要約、埋め込み検索、Obsidian双方向同期、Web UIでの編集

### #92 Smart Notifications（実装済み）

- 入力: 学習タスク、復習、試験、就活ES期限、面接、就活TODO
- 出力: 重大度・期限・残り日数・理由・推奨アクション付きの通知候補
- 方式: 読み取り専用。外部通知・メール送信・既読保存は行わない
- CLI: `notify`、Skill: `personal.notifications`、Main Agent: 「通知」、GUI: `/notifications`
- 未実装: OS通知・メール配信、既読・スヌーズ、配信履歴

### #89 Exam Question Generator（実装済み）

- 入力: Markdown ノート、`Q:/A:/解説:` 形式の過去問
- 出力: 出典・タグ・難易度・解答・解説付きの問題、学習記録ベースの弱点候補
- 方式: ローカル決定論。定義・箇条書き・強調語・過去問 Q/A のみを使用し、出典のない問題は生成しない
- CLI: `exam generate`、Skill: `university.exam`、Main Agent: 「「OS」の試験問題を作って」、GUI: `/exam`
- 保存: `--out` 指定時のみ。既存ファイルは `--force` なしで上書きしない
- 未実装: 解答履歴・正答率分析、選択式、問題編集、PDF/画像取り込み

### #64 Coding Agent（dry-runオーケストレーション、実装済み）

- 入力: タスク文字列/ファイル、GitHub Issue（任意）、unified diff、テストコマンド、base ブランチ
- 出力: リポジトリ状態、ブランチ名、パッチ検証、テスト計画、手順、警告、次のコマンド
- CLI: `code plan`（読み取り専用）/ `code apply`（明示実行）/ `code status`
- `apply`: クリーンな worktree でブランチ作成 → パッチ適用 → テスト実行。commit/push/PR/merge は行わない
- 安全: シェル実行なし、git の許可コマンドのみ、dirty/base不在/ブランチ重複/パッチ不正/テスト失敗で停止
- Issue: `gh issue view` による読み取りのみ。gh 未導入・未認証時はエラー
- コード生成: 行わない。パッチはユーザー提供の unified diff
- 未実装: LLMコード生成、自動commit/push/PR、複数パッチ、レビュー、GUIからの実行

### #67 読み取り専用ローカルGUI（実装済み）

- 起動: `ryotaos gui`。既定は `127.0.0.1:8765`、`--port 0` で自動割当、`--check` で読み取り検証
- ページ: 概要 / 学習 / フィットネス / 就活 / 知識 / 計画
- 概要: 各DBの集計、直近14日の予定、DBの有無と `user_version`
- 知識: 一覧、FTS5検索（短語はLIKE）、タグ絞り込み、詳細表示
- 実装: `core/gui_data.py`（読み取り専用集計）、`services/gui_server.py`（HTML/HTTP）、`ryotaos/gui_cli.py`
- 安全: SQLite `mode=ro`、DB未作成時はファイルを作らない、GET/HEADのみ、loopback bind + Host制限、HTMLエスケープ、CSP/nosniff/no-store/frame拒否
- 依存: Python標準ライブラリのみ。JavaScript・CDN・外部通信なし
- 未実装: GUIからの書き込み、認証、ページネーション、グラフ、Docker配布

### #70 Docker パッケージング（実装済み）

- `Dockerfile`: `runtime` / `test` のマルチステージ。Python 3.12 slim、git 入り、非 root（uid/gid 10001）
- `compose.yaml`: CLI 用 `ryotaos`、GUI 用 `gui` プロファイル。`./data` / `./logs` を bind、`./config` は読み取り専用
- `.dockerignore`: 個人データ、ログ、仮想環境、`config/settings.json` を除外
- GUI: `--allow-container-bind` で `0.0.0.0` / `::` のみ許可。Host 制限・loopback 公開ポートは維持
- CI: Docker test イメージで ruff + pytest、runtime イメージで `--help` を実行
- 未実装: GUI の書き込み・認証、講義パイプラインのコンテナ対応（mlx-whisper / ffmpeg）

### #76 リリースバージョニングと GHCR 公開フロー（実装済み）

- `core/version.py` を唯一のバージョン源にし、`--version` を追加
- `pyproject.toml` / Dockerfile の既定値同期をテスト
- runtime イメージに OCI ラベルを付与
- `v*` タグ時のみ、version 検証 → test イメージ実行 → GHCR 公開
- 安定版のみ `latest` を更新。通常 push / PR では公開しない
- 未実装: GHCR への実公開、マルチアーキテクチャ、GitHub Release、署名

### #79 読み取り専用ダッシュボード（実装済み）

- `/` に今日のTODO、学習計画と進捗、Study Analytics、Fitness、Career、講義ジョブ、Watcher状態、version を集約
- `StudyStore(readonly=True)` と既存 `build_agenda` / `study_analytics.analyze` を再利用
- `jobs.db` は読み取り専用SQLで集計。WatcherはmacOS launchdを読み取り、非対応環境は明示
- 日本語UI、レスポンシブCSS、loopback/Host制限を維持。認証変更なし
- テスト: pytest 297 passed、Docker test image 297 passed、compose GUI表示確認

### #81 Approval-first GUI Write 設計（設計済み）

- `docs/approval_first_gui_write.md` に入力 → プレビュー → 承認 → 実行 → 結果確認を定義
- 操作allowlist、Low/Medium/Highのリスク分類、操作状態 machine、承認トークン、監査ログ、二重実行防止
- CSRF、Origin/Referer、Host制限、loopback限定、個人データ外部送信なし
- 書き込み有効化・認証変更・破壊的操作・初回リリース公開はユーザー承認必須
- 実装は未着手。次フェーズは操作レコードと状態機械（書き込み無効）を別Issueで実装

### 以降

- GUI Write の実装判断（認証方式の承認が必要）、マルチアーキテクチャ配布。
- Main Agent との自然言語連携を GUI Write 完了後の次候補としてIssue化する。
- 各領域で「記録 → 分析 → 提案」の順に実装する。

## 5. データ設計の原則

- 個人データは `data/` 配下、Git 管理外。
- 既存ファイルの削除・上書きは既定で禁止。`--force` と dry-run を用意。
- 学習・健康・就活データはローカル保存を既定とし、外部送信は明示的 opt-in。
- スキーマ変更は migration を用意し、既存 DB を破壊しない。
- バックアップは読み取り専用コピーから開始し、自動削除はしない。

## 6. 品質基準

- `pytest` 成功、`ruff` 成功、既存テストの回帰なし。
- 新機能は単体テストと、必要なら一時ディレクトリでの統合テストを追加。
- 失敗時に原本を失わない。途中ファイルは atomic rename。
- 再実行しても重複・上書きしない。
- README と docs を更新する。
- PR に変更概要、テスト結果、リスク、関連 Issue を記載する。

## 7. 承認が必要な操作

- main へのマージ
- 既存データの削除、大量のファイル移動
- force push、履歴の破壊的変更
- 秘密情報の外部送信、有料 API の利用開始
- 外部サービスへの投稿、個人情報の公開

承認が必要な地点に到達したら、作業を止めて変更内容と検証結果を報告する。

## 8. 次のマイルストーン

1. 要約とノート生成を main に導入する。
2. 学習記録と計画を導入し、「今日は p98-p100」を記録できるようにする。
3. Anki 連携で復習ループを作る。
4. Skill Registry を使った自然言語ルーティングの試作に進む。
