# RyotaOS 現状整理

最終更新: 2026-12-31
基準コミット: `7dbc090`（#275 ユーザーマニュアル追加後）
調査方法: リポジトリ、Git 状態、テスト、CI、launchd サービス、SQLite ジョブ、データディレクトリを読み取り確認

## 1. サマリ

RyotaOS は「講義動画を置くと、科目判定・音声化・文字起こし・配置まで自動で行う」状態まで到達している。
University System の中核パイプラインと常駐監視は実装済みで、テストと CI も動作している。

次のボトルネックは「日々の情報を判断に変えること」と「安全な書き込みの実装判断」である。
要約・Markdown ノート・学習記録・学習計画・Anki 候補生成・期間別学習分析・日次/週次計画・フィットネス記録・就活管理・Main Agent の自然言語ルーティング・Knowledge Management・Coding Agent の dry-run・Local Coding Agent（Ollama Tool 実行・A/B 評価・実行品質改善: Tool Protocol / 完了検証 / Step Budget / 未見 holdout / Execution Trace）・読み取り専用 GUI・Daily Assistant・Smart Notifications・Exam Question Generator・Agent Control Center（Agent/Skill 実行分析・Tool 成功率・モデル使用状況・Multi-Agent 設計レビュー可視化・自律開発タスク/レビュー/承認可視化）・Multi-Agent Company の役職レジストリ（Phase 1）・Multi-Agent Review（Phase 2、決定論的役職別レビュー）・Multi-Agent × Coding Agent 連携（Phase 4、8役職の設計レビューと設計コンテキスト）・Multi-Agent Meeting Orchestrator（必要役職選択、会議進行、意見の相違、CEO 統合、上限・高リスク停止）・ローカル LLM 役職レビュー（Phase 3、JSON Schema 検証・timeout・安全フォールバック）・Local LLM Provider（Ollama）・Web App Generator（TODO / 筋トレ管理テンプレート、ローカル E2E 検証済み）・Focus & Behavior Optimization System（Phase 1〜4: GUI、Adaptive Focus、Experiment、Study 連携）・Personal Insights（学習・集中・筋トレ・就活の横断分析）・iPhone PWA 対応（manifest、Service Worker、レスポンシブ /focus）・Docker パッケージング・リリースバージョニングは実装済み。macOS の強制アプリ制限は調査・設計ゲートのみ（実装しない）。GUI から自然言語の読み取り操作、今日の横断サマリ、通知候補、ノート・過去問からの問題生成、Agent・ジョブ・承認待ち・実行履歴・エラーの横断確認を利用できる。Approval-first GUI Write は Phase 1（基盤）と Phase 2A〜2E（承認フロー、Dry-run、重複防止、通知、一括承認、自然言語操作案）、ドメイン書き込み（`--enable-domain-write`）を実装済み。ドメインDBへの書き込みは loopback 限定の明示フラグとプレビュー→承認→実行でのみ有効化できる。次は Multi-Agent の GUI 拡張、知識検索の強化、フィットネス分析の高度化である。

## 2. Git / CI

| 項目 | 状態 |
|---|---|
| main | 最終確認時点の `origin/main` は `7dbc090`（#275 ユーザーマニュアル追加） |
| 未マージ PR | #277（#276 Backup & Recovery） |
| テスト | `pytest` 838 passed（#276 Backup & Recovery 追加後） |
| Lint | `ruff check .` 成功 |
| CI | GitHub Actions（ruff + pytest + Docker build）成功 |
| リリース | `v*` タグで GHCR 公開 workflow を追加済み（実公開は未実行） |
| ブランチ運用 | Issue ごとに `feature/<issue>-<slug>` |

## 3. 実装済み

### Core

- `core/config.py`: `config/settings.json` と環境変数による設定。`DATA_ROOT`、Downloads、DB、ログ、監視間隔を外部化。
- `core/state.py`: SQLite ジョブストア。状態、出力、警告、エラー、試行回数、fingerprint 重複排除。
- `core/logging.py`: ローテーション付きファイルログ。
- `core/skill.py` / `core/registry.py`: Skill 契約、登録、一覧、例外の構造化実行。
- `core/skill_validation.py`: Main Agent 実行前の action・型・長さ・入れ子の構造検証。
- `core/agent_log.py`: Main Agent の実行意図・Skill・状態をローカル JSONL に記録。個人 payload は保存しない。
- `core/version.py`: `__version__` を唯一のバージョン源にし、`pyproject.toml` と Dockerfile の既定値同期をテスト。
- `core/study.py`: `StudyStore(readonly=True)` により、既存の分析・計画APIをDB書き込みなしで再利用。
- `ryotaos/cli.py`: `--version`、`lecture process/batch`、`jobs list/retry`、`watcher run/start/stop/status/logs`、`skills list/specs`、`study log/status/task/exam/plan/analytics`、`focus goal/consent/app/session/status/analyze/suggest`、`planning today/week/task/capacity/carry/review`、`fitness exercise/log/sets/body/wellness/status/suggest/analytics`、`career company/applications/interview/question/task/deadlines/summary`、`review`、`agent ask/route/intents/propose`、`notify`、`exam generate`、`knowledge add/import/list/search/ask/show/edit/tag/tags/stats/export`、`code plan/apply/status/webapp/agent/requirements/design/pr-plan/evaluate/e2e`、`code design --llm`、`backup create/list/history/verify/restore-test/restore/restore-files/prune`、`gui`（ローカル GUI、`--check` / `--readiness`、`--enable-dry-run` / `--enable-focus-write` / `--enable-domain-write` / `--enable-improvement-write` / `--enable-self-improvement-write` で loopback 限定の承認フローを有効化）。
- `core/study.py` / `ryotaos/study_cli.py`: 学習記録・タスク・試験日・計画を `data/study.db` に保存。
- `core/study_plan.py`: 試験日から逆算する決定論的プランナー。復習日、休日、未達を計算。
- `core/study_analytics.py`: `study.db` を読み取り、期間別の学習量、タスク、試験、計画不足を集計。
- `core/exam_generator.py`: ノートの定義・箇条書き・強調語と過去問の Q/A から、出典・解答・解説付き問題を生成。弱点候補は Study Analytics の読み取り結果と生成タグから作る。DB書き込みなし。
- `core/notifications.py`: 学習・就活の期限、試験、面接から通知候補を生成。重大度・理由・推奨アクション・重複排除。DB書き込み・外部送信なし。
- `core/planning.py` / `ryotaos/planning_cli.py`: 日次/週次 TODO、優先度、見積時間、日別学習可能時間、繰越、日次/週次レビュー。
- `core/fitness.py` / `ryotaos/fitness_cli.py`: 種目・セット・体重・体脂肪率・睡眠・疲労の記録と、期間サマリ・漸進的負荷の目安・期間別分析（前期間比較、部位/種目別、推定1RM最高記録、体調推移）。`fitness_analytics` と `FitnessStore(readonly=True)` はDBを作成しない。
- `core/career.py` / `ryotaos/career_cli.py`: 企業・応募・選考履歴・ES期限・面接・質問・TODO・就活分析。
- `core/knowledge.py` / `ryotaos/knowledge_cli.py`: 知識ソースの登録・抽出的要約・タグ・全文検索・出典付き抜粋回答・取り込み・Obsidian向け書き出し。`KnowledgeStore(readonly=True)` で検索・回答時にDBを作成・更新しない。
- `core/backup.py` / `ryotaos/backup_cli.py`: SQLite Online Backup API によるバックアップ、SHA-256 / `integrity_check` 検証、manifest / 履歴、隔離復元テスト、`--confirm` / `--replace` 付き DB 復元、pre-restore バックアップ、置換失敗時ロールバック、opt-in ファイルバックアップ、`--apply` 付き保持管理を実装（`docs/backup_recovery.md`）。
- `core/gui_data.py` / `ryotaos/gui_cli.py`: 既存 SQLite を `mode=ro` で読み取り、GUI 用の集計・一覧・検索を返す。DB が無い場合は作成しない。
- `core/gui_write.py`: 承認フローの基盤。操作DB、状態機械、原子的トークン消費、TOCTOU、監査ハッシュチェーン、Idempotency Key、セッション/CSRF。
- `core/agent_control.py`: Agent 実行ログ、講義ジョブ、承認操作、Watcher、Coding Agent、自律開発タスク（`autonomous_development.jsonl`）、実行トレース（`execution_traces.jsonl`）の状態・レビュー・テスト・再試行・時間・トークン・承認状態を `mode=ro` で集約。DB・ログ・外部サービスを変更しない。
- `core/agent_roles.py`: Multi-Agent Company の8役職（責務・判断基準・Skill・権限・出力スキーマ・レビュー観点）とスキーマ検証。安全ルールを無効化できる役職を持たない。LLM・DB書き込みなし。
- `core/llm.py` / `ryotaos/llm_cli.py`: Ollama 接続、モデル一覧・詳細・ライセンス、推論、Tool Calling、JSON、タイムアウト、推論時間・メモリ計測。loopback のみ、有料 API への自動フォールバックなし。
- `core/focus.py` / `ryotaos/focus_cli.py`: 学習目標、集中セッション、中断、振り返り、同意ベースのアプリ使用ログを `data/focus.db` に保存し、期間分析とルールベースの Soft Focus 提案を生成。アプリ強制制限・外部送信・LLM は使わない。
- `core/tools.py`: Coding Agent 向け Tool Registry。workspace 制限、読み/書き/実行権限、サイズ制限、秘密情報拒否、timeout、実行ログ、重複防止。
- `agents/local_coding_agent.py` / `ryotaos/coding_cli.py code agent`: ローカル LLM による生成・編集・テスト・最大3回修正。`data/workspace` のみを操作し、commit/push/PR/merge は行わない。任意で Failure Learning を利用し、失敗分類を記録して次回の同種タスクへ安全な固定ガイダンスのみを追加する。
- `core/execution_trace.py` / `agents/local_coding_agent.py`: Coding Agent の実行を一意な `trace_id` ごとに `data/logs/execution_traces.jsonl` へ記録する。Tool 呼び出し・ファイル変更・テスト・Auto-fix・max_steps・完了判定の根拠を allowlist 形式で保存し、生出力・ファイル本文・秘密情報・絶対パスは含めない。`/control` と `agent control` で読み取り専用表示する（`docs/execution_trace.md`）。
- `core/reliability_analytics.py` / `ryotaos/agent_cli.py agent reliability`: Execution Trace と失敗学習ログから 7日/30日単位の信頼性指標・モデル別比較・前期間比を読み取り専用集計する。終了済み実行が5件未満の期間は傾向を断定しない（`docs/reliability_analytics.md`）。
- `core/failure_patterns.py` / `ryotaos/agent_cli.py agent patterns`: 反復 Tool 呼び出し、final Tool 誤用、公開 API 互換性違反、max_steps 到達、ファイル未編集完了、テスト失敗後の修正未完了を読み取り専用検出し、件数と関連 trace_id を返す（`docs/failure_patterns.md`）。
- `core/improvement_issues.py` / `ryotaos/agent_cli.py agent improvements`: 失敗パターンから優先度・再現条件・想定原因・改善案・受け入れ条件・trace_id 付きの Issue 下書きを生成し、既存案との重複候補を検出する。GitHub への自動作成は無効（`docs/improvement_issue_generator.md`）。
- `core/reliability_dashboard.py` / `services/gui_server.py` / `core/agent_control.py`: `/control` に読み取り専用の Agent Reliability Dashboard を追加し、直近30日の成功率・失敗率・エラー分類・モデル別比較・失敗パターン・改善Issue候補・過去の改善結果を表示する（`docs/agent_control_center.md`）。
- `core/improvement_verification.py` / `ryotaos/agent_cli.py agent verify`: 改善前後 Benchmark の条件一致を確認し、テスト成功率・Security・トークン・実行時間の差分を比較する。条件不一致や指標不足は効果不明とし、`--save` 時のみ `data/logs/improvement_verifications.jsonl` へ追記する（`docs/improvement_verification.md`）。
- `services/self_improvement.py` / `ryotaos/agent_cli.py agent self-improve`: Execution Trace → Failure Pattern → Reliability Analytics → Improvement Proposal → Approval を run として統合し、段階・状態・エラーを `data/self_improvement/runs/` へ保存する。採用はユーザー承認まで待機し、`--resume` は未実行の分析段階だけを安全に補完する（`docs/self_improvement_orchestrator.md`）。
- `services/self_improvement_approval.py` / `services/approval_flow.py` / `services/gui_write_server.py`: 改善提案の詳細確認・採用（`self_improve.accept`）・拒否（`self_improve.reject`）・高リスク追加承認（`self_improve.additional_approve`）を既存の承認フローへ統合。プレビューと一回限りトークン、提案指紋・run 状態の再検証、承認後のすり替え拒否、高リスク時の再認証 + 確認フレーズ、拒否後の後続 stage 停止を実装。CLI `agent self-improve --detail/--accept/--reject/--additional-request/--additional-approve` と GUI `/write/self-improve`（`gui --enable-self-improvement-write`）で操作できる（`docs/self_improvement_approval.md`）。
- `services/failure_learning.py` / `ryotaos/coding_cli.py code failures`: Coding Agent の失敗を14分類（security_rejected / timeout / context_insufficient / git_error / file_path_error / invalid_code / llm_error / fix_limit / test_failure / repeated_operation / tool_error / max_steps / requirement_unclear / other）し、秘密情報をサニタイズして `data/logs/failure_learning.jsonl` に保存。同一タスク種別の上位2分類の固定ガイダンスだけを次回プロンプトへ適用し、生の過去内容は再利用しない。安全ルール・権限・承認ゲートは変更しない。`code failures` で集計・最近の失敗・適用予定対策を表示する。
- `agents/meeting.py` / `ryotaos/coding_cli.py code meeting`: 動的チーム選択で必要な役職だけを選び、要件定義→技術設計→UI/UX→リスク評価→実装計画→テスト計画→CI/運用→CEO 統合の会議を決定論的に進行する。各役職の発言・懸念・代替案・根拠、意見の相違、最終決定、実行計画案（未承認・実行不可）を返し、CEO を含むどの役職も安全ルールを無効化できない。役職数・呼び出し数・時間の上限超過や高リスク判定では実行せず停止してユーザーへ報告する。DB・ログ・外部サービスを変更しない。
- `services/team_selection.py` / `ryotaos/coding_cli.py code team`: タスク種別・難易度・リスクを決定論的に判定し、既存8役職から必須2役職（Engineer/QA）と条件付き追加役職（PM/CTO/Security/UI-UX/DevOps/CEO）を選択する。小規模修正は Engineer+QA、通常開発は PM+CTO+Engineer+QA、認証・DB・セキュリティは CTO+Security+Engineer+QA+DevOps を基本とし、高難易度Webアプリのみ全8役職を選択する。選択理由・除外理由・リスク根拠・独立検証でない旨を返し、`build_design_review` / `code design --llm --team` / `code auto` のレポート要約へ連携。高リスク時は承認要否を立てるのみで安全ルールを緩和しない。
- `services/approval_flow.py` / `services/gui_write_server.py`: プレビュー・承認・拒否・実行・監査・通知・一括承認・Undo設計・自然言語案のGUI。`--enable-domain-write` では承認後に study/fitness/career/knowledge/focus の Low リスク操作のみ反映し、ログインは最大30日の永続 HttpOnly Cookie（HTTPS では Secure）で保持する。
- `services/university_organization.py` / `services/university_move.py` / `ryotaos/university_cli.py`: 大学データの読み取り専用スキャン・重複検査・命名統一・manifest/plan 生成と、高リスク承認（`university.move`）付きの P2 移動。`university move` は読み取り専用プレビュー、`move-request` は確認フレーズ付き依頼、`move-approve --confirm-phrase ... --reauth --confirm` は計画指紋・SHA-256 再検証後に `action=move` のみを移動する。上書き禁止・シンボリックリンク不追跡・途中失敗時ロールバック・ジャーナル記録・成功後レポート再生成を行う。GUI は `--enable-university-write` の `/write/university` で同じ承認フローを利用できる（`docs/university_organization.md`）。
- `services/web_app_generator.py` / `ryotaos/coding_cli.py code webapp`: 自然言語の仕様から TODO アプリまたは筋トレ管理アプリ（FastAPI + SQLite + React/Vite + Docker Compose）を `data/workspace` 配下にテンプレート生成。筋トレ管理は複数ページ（記録/履歴/分析）、`/api/workouts` CRUD、`/api/workouts/progress`、フォーム検証、履歴検索、種目別の最大重量/ボリューム成長グラフ（SVG）、`volume.test.ts` / `analytics.test.ts`、起動・テスト・API・自動修正手順を含む README を持つ。仕様キーワードから画面構成（`screen_plan`）を生成して結果と README に記録し、`code e2e` レポートに自動修正条件・結果（`auto_fix`: 最大3回、失敗検出、エラー取得、修正適用、再テスト、成功/未修正件数）を明示する。`FITNESS_DB_PATH`、`/healthz`、frontend Dockerfile、loopback 限定 Compose を含み、`scripts/webapp_e2e.py` と `code e2e`（筋トレ管理は設計レビュー・レビュー保存・ローカル起動・Docker Compose 検証も含む）で検証済み。既存ファイルは `--force` なしで拒否し、commit/push は行わない。
- `services/agent_ab_evaluation.py` / `ryotaos/coding_cli.py code ab-eval`: Coding Agent 単独（A）と Coding Agent + Multi-Agent Review（B）を同一モデル・プロンプト・テスト条件・別ワークスペースで比較し、テスト成功率・発見バグ数・セキュリティ指摘数・実装/推論時間・トークン使用量・修正回数をレポート JSON に保存する。総合的な勝敗判定はせず、レビューが承認必須の場合は自動修正しない。
- `services/agent_benchmark.py` / `ryotaos/coding_cli.py code benchmark`: 8課題（Pythonバグ修正、pytest失敗調査、FastAPI、SQLite CRUD、React、TypeScript、Webアプリ生成、リファクタリング）を独立ワークスペース・独立 hidden pytest で実行し、課題/テスト成功率、修正回数、実行・推論時間、トークン、RSSメモリ、セキュリティ違反、実行条件を `data/benchmark/` のレポート JSON に保存する。依存は stdlib + pytest のみ（FastAPI は shim、React/TS は静的仕様チェック）。既存プロジェクト・有料API・外部送信・commit/push/PR/merge は使わない。`--suite unseen` で改善前後比較用の未見 holdout 4課題（`services/agent_unseen_benchmark.py`）を実行でき、完了検証拒否・再計画回数・コンテキスト圧縮・最大ステップ到達率も記録する。
- `core/completion_verification.py` / `core/step_budget.py`: `final` を終了応答へ正規化し、登録済み Tool のみ実行。完了時にワークスペース差分・必須ファイル・テスト成功・公開 API 互換（例外型を含む）・既存テスト不変を独立検証し、未達なら完了を拒否する。同一の未登録 Tool 呼び出しは再実行せず、残りステップ・チェックポイント・再計画イベント・進捗要約による履歴圧縮を記録する（`docs/execution_quality.md`）。
- `services/autonomous_development.py` / `ryotaos/coding_cli.py code auto`: Issue / タスクから要件分析、新規 worktree・ブランチ、設計レビュー、実装、テスト、コードレビュー、PR 提案、high リスク承認依頼までを実行する。commit / push / PR / CI / merge は `dev.autonomous.deliver` の承認（再認証 + 確認フレーズ + ワンタイムトークン）後の `code auto-approve` に限定し、CI 成功と merge 許可が揃う場合のみ Squash Merge する。

### Agents

- `agents/main_agent.py`: 自然言語を既存 Skill に振り分ける決定論的ルーター。学習・計画・フィットネス・就活・知識検索・Daily Assistant に対応。読み取りは即時実行、書き込みは `--execute` で承認。外部API・LLM不使用。`propose_write` は操作案を生成するだけでDBを変更しない。
- `agents/natural_actions.py`: 自然言語から学習・筋トレ・就活に加え、改善提案の採用/拒否・実験の開始/終了/評価・計画調整案の適用/拒否の構造化操作案を生成し、スキーマ検証とプレビューまでを行う。対象が曖昧・状態不正なら確認を求める。DB変更なし。
- `agents/explain.py`: Main Agent の実行結果を日本語で説明する Formatter。
- `agents/daily_assistant.py`: 学習・復習・試験・課題・就活を横断し、期限・重要度・見積時間で優先順位を付ける読み取り専用アシスタント。未登録項目は生成しない。
- `agents/main_agent.py`: 試験問題生成を `university.exam`、通知候補を `personal.notifications`、個人改善の分析・提案・実験・適応計画を `personal.improvement` にルーティング。対象ID未指定時は確認質問を返す。
- `agents/coding_agent.py`: タスク/Issueからブランチ作成・パッチ適用・テスト・PR手順を扱う dry-run オーケストレーター。commit/push/PRは自動実行しない。
- `agents/multi_agent_review.py` / `ryotaos/review_cli.py`: 既存8役職レジストリを再利用し、diff とテストログから役職別レビューを決定論的に生成。通常4役職、重要変更は Security/DevOps を追加。テスト失敗・未提供は `request_changes`、危険パターン・秘密情報・削除・認証関連は `needs_user_approval`。読み取り専用で LLM/外部 API なし。
- `agents/agent_company.py`: 8役職の設計意見・リスク・代替案を決定論的に生成し、Coding Agent の設計コンテキストへ変換する。独立検証ではない検証メタデータを付与し、安全ルールの上書きを拒否する。`code design` と `code plan/agent/pr-plan --design` で利用。読み取り専用で LLM/外部 API なし。
- `agents/llm_role_review.py`: 既存の Role Registry と Ollama Provider を再利用し、同一モデルで8役職を順次レビューする。JSON Schema 検証、1役職 timeout、全体時間上限、最大役職数、モデル名・実行時間・トークン指標の記録、失敗時の決定論的フォールバックを実装。LLM は承認必要性の追加のみ可能で、品質ゲートには使用しない。読み取り専用で有料 API なし。

### Skills

- `skills/media/video_to_audio.py`: ffmpeg 音声化。atomic rename、ffprobe 検証、上書き保護、JSON 出力。
- `skills/university/transcribe.py`: mlx-whisper 文字起こし。日本語、時刻付き TXT、空結果失敗、atomic rename、上書き保護。
- `skills/university/course_generator.py`: 科目フォルダ生成、`courses.json` 登録、`filename_patterns`、曖昧判定、NFKC 正規化。
- `skills/university/summarize.py`: 時刻付き文字起こしからローカル抽出要約（MD/JSON）。外部 API 不使用。
- `skills/university/note_generator.py`: 文字起こしと要約から Markdown ノートを生成。要約なしでも抜粋と全文で作成。
- `skills/university/study.py`: 学習記録・タスク・試験日の Skill。
- `skills/university/study_planner.py`: 学習計画の Skill。`university.plan` として登録。
- `skills/university/anki_generator.py`: 要約/ノートから Anki 候補 TSV を生成。`university.anki` として登録。
- `skills/university/study_analytics.py`: 学習分析 Skill。`university.analytics` として登録。
- `skills/university/planning.py`: 日次/週次計画とレビューの Skill。`university.planning` として登録。`replan` は `study_planner`、`analytics` は `study_analytics` へ委譲。
- `skills/health/fitness.py`: 筋トレ・体重・体調・分析の Skill。`health.fitness` として登録。
- `skills/career/application_tracker.py`: 企業・応募・選考・TODO の Skill。`career.applications` として登録。
- `skills/career/interview_manager.py`: 面接・質問・逆質問の Skill。`career.interviews` として登録。
- `skills/career/career_analytics.py`: 期限・集計の Skill。`career.analytics` として登録。
- `skills/knowledge/knowledge_base.py`: 知識の登録・検索・出典付き回答・タグ・統計・書き出しの Skill。`knowledge.base` として登録。
- `skills/personal/daily.py`: 今日の横断サマリ Skill。`daily.summary` として登録。
- `skills/university/exam_generator.py`: ノート・過去問から問題を生成する Skill。`university.exam` として登録。
- `skills/personal/notifications.py`: 通知候補 Skill。`personal.notifications` として登録。
- `skills/personal/improvement.py`: 個人改善の読み取り専用 Skill。`personal.improvement` として登録し、insights/behavior/proposals/experiments/experiment/plan_adjustments を返す。DB未作成時は作成しない。

### Services

- `services/lecture_pipeline.py`: 科目判定 → 音声化 → 文字起こし → 原動画移動 → ジョブ記録。失敗時は原本を保持。
- `services/downloads_watcher.py`: Downloads のポーリング監視。安定判定（10秒×3回 + 30秒静止）、一時ファイル除外、未分類の保留、再警告抑制。
- `services/downloads_watcher/service.sh`: launchd 登録。Python watcher を起動。
- `core/improvement_loop.py` / `ryotaos/improvement_cli.py`: 実測根拠から改善提案を生成・保存し、重複を防止する。採用・拒否・更新は `improvement.proposal.*` の承認フロー操作として実行する。採用済み提案の改善実験は開始前スナップショットを保存し、実施期間と比較して効果を判定する（サンプル不足は効果不明、因果断定なし）。評価済み実験から翌週計画の小幅な調整案を生成し、承認フロー経由でのみ既存 replan を適用する。
- `core/behavior_analysis.py` / `ryotaos/behavior_cli.py`: 時間帯別集中、アプリ利用・切り替え、中断・復帰、計画達成、進捗、休憩、曜日、予定差を読み取り専用で分析する。同意が無効なアプリログは出力しない。
- `core/personal_insights.py` / `ryotaos/insights_cli.py`: 学習・集中・筋トレ・就活の既存分析を読み取り専用で横断し、実データを根拠にした提案とデータ不足を返す。DB未作成時は非作成。GUI の `/insights` からも閲覧できる。
- `services/gui_server.py`: 標準ライブラリのみの読み取り専用 HTTP/HTML サーバー。ダッシュボード、個別ページ（`/fitness` に28日分析を含む）、`/daily`、`/notifications`、`/assistant`、`/exam` を提供。loopback bind、Host 制限（userinfo・不正 IPv6 も拒否）、GET/HEAD のみ、CSP/nosniff/no-store/frame 拒否。Docker 用の `--allow-container-bind` は `0.0.0.0` / `::` のみ許可。
- `Dockerfile` / `compose.yaml` / `.dockerignore`: CLI と GUI のコンテナ実行。runtime / test のマルチステージ、非 root、capability 全削除、`no-new-privileges`、read-only root、OCI バージョンラベル、データ・ログ・秘密情報を除外。
- `.github/workflows/release.yml`: `v*` タグ時のみ version を検証し、test イメージを実行してから runtime を GHCR へ公開。`latest` は安定版のみ。

### データ / 設定

- `config/courses.json`: 科目名と判定パターン。現在はマルチメディア情報処理とオペレーティングシステムを登録。
- `config/settings.example.json`: 設定例。`config/settings.json` は Git 管理外。
- `data/logs/execution_traces.jsonl`: Coding Agent 実行トレース（allowlist のみ、読み取り専用表示）。
- `data/jobs.db`: 講義処理ジョブ。`data/university/<slug>/{lectures,audio,transcripts,notes,assignments,anki,exams}`。
- `data/backups/`: `backup` CLI が作成する DB / opt-in ファイルのバックアップ、manifest、履歴。個人データを含むため共有しない。
- `data/study.db`: 学習記録・計画・レビュー（`user_version` 3）。`data/fitness.db`: 筋トレ・体重・体調（`user_version` 1）。`data/career.db`: 企業・応募・選考・面接・TODO（`user_version` 1）。`data/knowledge.db`: 知識ソース・タグ・検索（`user_version` 1）。`data/focus.db`: 学習目標・同意・集中セッション・中断・振り返り・アプリ使用ログ。
- `data/`、`logs/*.log`、`.venv/`、`config/settings.json` は Git 管理外。

### テスト

- 単体: 科目判定、音声化、文字起こし、設定、状態、Pipeline、Watcher、CLI、Skill Registry、要約、ノート、学習記録、学習計画、Anki 候補、学習分析、Focus 記録・分析・提案、計画・レビュー、フィットネス記録・分析、就活管理、Main Agent ルーティング、知識管理・出典付き回答、Coding Agent、Multi-Agent Review、Multi-Agent 設計レビュー（E2E を含む）、Multi-Agent Meeting Orchestrator（役職選択・上限停止・高リスク停止・スキーマ検証）、ローカル LLM 役職レビュー（JSON Schema・timeout・フォールバック・CLI）、Web App Generator テンプレート/E2E スクリプト、Backup & Recovery（作成・検証・改ざん検出・復元テスト・dry-run・事前バックアップ・ロールバック・ファイル復元・prune・権限）、GUI データ集計・HTTP・CLI
- SQLite 接続の close 回帰テスト
- Docker: test イメージ内の ruff + pytest、runtime イメージの `--help` / `--version` / uid=10001 / OCI ラベル、compose 設定、GUI の `/healthz` を確認
- リリース: version / pyproject / Dockerfile の同期、`--version`、タグ限定 workflow、タグ不一致の拒否を確認
- ダッシュボード: 8セクション、DB未作成時の非作成、読み取り前後のDBハッシュ不変、readonly書き込み拒否、Watcher状態解析を確認
- Main Agent GUI: 読み取り Skill のルーティング、書き込み拒否、XSS エスケープ、実行ログ、スキーマ検証、POST 拒否を確認
- Daily Assistant: DB未作成時の非作成、DBハッシュ不変、期限切れ・面接・試験の優先順位、Personal Insights連携（根拠付き改善提案・推奨集中時間・データ不足）、CLI JSON、GUI/自然言語連携を確認
- Behavior Analysis: データなし、日付境界・タイムゾーン、同意無効時のアプリログ非出力、中断/復帰/休憩、計画達成、進捗バケット、曜日傾向、CLI JSONを確認
- Personal Improvement Loop: 提案生成・重複防止・根拠必須、承認フロー経由の採用/拒否/更新、Dry-run非変更、二重実行防止、状態遷移拒否を確認
- Improvement Experiments: 開始前スナップショット・前後比較・サンプル不足時の効果不明・因果断定なし・早期終了拒否・交絡要因記録・承認フロー経由の開始/終了/評価・二重実行防止・Dry-run非変更・CLI参照を確認
- Adaptive Planning: 評価済み実験から小幅調整案生成・重複防止・180分上限・効果不明スキップ・計画未変更・承認後のみ replan・旧計画 superseded・変更前後保存・古い計画の適用拒否・拒否/CLI参照を確認
- NL Improvement Integration: `personal.improvement` の読み取り専用参照とDB非作成、改善意図ルーティング、自然言語操作案のスキーマ検証、曖昧・対象なし・状態不正時の確認質問、操作案作成時のDB不変、承認フロー実行と二重実行防止、CLI/GUI連携を確認
- Self-Improvement Approval: 承認前は run 状態不変、通常採用 / 拒否の遷移、二重承認・トークン再利用・期限切れ拒否、承認後の提案すり替え拒否、同時実行で 1 件のみ成功、`--resume` で承認状態不変、破損 run JSON の安全な失敗、高リスク追加承認（再認証・確認フレーズ必須・未再認証拒否）、CLI / GUI 連携、他 write モードでの拒否、秘密値の非保存を確認
- Personal Insights: 4DB横断、DB未作成時の非作成、読み取り前後のDBハッシュ不変、根拠付き提案、データ不足の明示、CLI JSON を確認
- Exam Generator: ノート/過去問の生成、重複排除、出典必須、未対応形式、CLI JSON、上書き拒否、弱点候補、Main Agent、GUI を確認
- Smart Notifications: DB未作成時の非作成、DBハッシュ不変、期限切れ・試験・面接・ES期限の優先順位、重複排除、Horizon、CLI JSON、Main Agent、GUI を確認
- ハードニング: GUI タグ正規化・LIKE エスケープ、Career 日付の datetime 正規化、Coding Agent の危険パッチ拒否、Host 検証を追加
- 実 ffmpeg を使ったスモーク確認済み（一時ディレクトリ）
- 実講義データを使ったテスト fixture は持たない（個人情報保護）

## 4. 部分実装

| 項目 | 現状 | 不足 |
|---|---|---|
| 科目管理 | `courses.json` の手動登録とパターン | GUI/CLI からの一覧・編集、シラバス連携 |
| 講義処理 | 音声化・文字起こし・要約・ノート・Anki 候補まで | 復習スケジュールとの連携 |
| ジョブ | 状態と出力を記録 | 自動リトライ、失敗通知、同時実行制御 |
| 学習記録 | 学習時間・ページ・タスク・試験日を記録し、期間別に分析 | 可視化、バックアップの定期自動実行 |
| 学習計画 | 試験日から日別計画・復習日・今日のタスクを生成 | カレンダー連携、遅延の自動再計画、複数教材の同時最適化 |
| 計画・レビュー | 日次/週次 TODO、優先度、見積時間、繰越、日次/週次レビューを保存 | 習慣、ポモドーロ、月次レビュー、カレンダー連携、GUI |
| Anki | 要約/ノートから Q/A・cloze 候補を TSV 出力 | AnkiConnect 連携、意味理解に基づく問題生成 |
| 監視 | ポーリングで安定判定 | fswatch イベント、停止/再開の CLI 状態表示 |
| Skill 呼び出し | Registry、`skills specs`、Main Agent からの単一ステップ実行を実装 | 既存 Skill の移行、複数ステップ分解 |
| フィットネス | 種目・セット・体重・体脂肪率・睡眠・疲労を記録し、期間サマリと漸進的負荷の目安を表示 | カロリー・タンパク質、増減量計画、BIG3 推定、停滞分析、グラフ |
| 就活 | 企業・応募・選考履歴・ES期限・面接・質問・TODO・期間分析 | ES本文、自己分析、OB/OG、SPI計画、カレンダー連携 |
| Main Agent | 自然言語を学習・計画・フィットネス・就活・知識・Daily Assistant の Skill にルーティング。読み取り即時/書き込み承認、スロット確認、GUI 読み取り実行、自然言語からの操作案生成 | 複数ステップ分解、長期記憶、LLM意図判定、本番書き込み |
| Knowledge | Markdown/テキスト/PDF取り込み、抽出的要約、タグ、FTS5検索、Obsidian向け書き出し。GUIで一覧・検索・詳細を閲覧 | YouTube/URL自動取得、外部LLM要約、埋め込み検索、Obsidian双方向同期、Web UIでの編集 |
| Coding Agent | Issue/タスクからplan/apply/status。パッチ検証、テスト、ブランチ作成、PR手順の提示 | LLMコード生成、自動commit/push/PR、複数パッチ、GUIからの実行 |
| Web App Generator | 自然言語から TODO アプリを `data/workspace` に生成。`/healthz`、Vitest、frontend Dockerfile、loopback Compose、E2E スクリプト | TODO 以外のアプリ種別、認証、マイグレーション、本番デプロイ、GUI 連携 |
| Multi-Agent Review | diff とテストログから 4/6 役職の決定論的レビューと判定。8役職の設計レビューを Coding Agent の計画・レビュー・PR 提案へ接続。ローカル LLM の役職別レビュー（同一モデル順次、JSON Schema、timeout、fallback、根拠表示）。会議オーケストレーター（必要役職選択、意見の相違、CEO 統合、上限・高リスク停止、実行不可の提案）を追加。SQLite 既存データや有料 API に依存しない | CI 実行連携、GUI、複数 LLM の比較・統合 |
| Focus System | 目標・集中セッション・中断・振り返り・同意ベースのアプリ使用ログ・期間分析・Soft Focus 提案 | アプリ強制制限（OS 権限/API 確認後）、GUI、通知/計画連携 |
| GUI | 読み取り専用のローカル Web UI に `/control`（Agent Control Center、Multi-Agent 設計レビューと最新テスト結果の表示）、`--enable-dry-run` で承認センター、操作プレビュー、監査ダッシュボード、通知センター、実行履歴、一括承認、Undo設計、自然言語操作案を提供 | 本番書き込み実装、Agent 停止/再開の実行、ページネーション、グラフ |
| Exam | ノート・過去問から出典・解答・解説付き問題を生成。CLI/Skill/Main Agent/GUI、弱点候補 | 解答履歴の保存、正答率分析、問題編集、PDF/画像取り込み |
| Notifications | 期限・試験・面接・ES期限を重大度付き通知候補として横断表示。CLI/Skill/Main Agent/GUI | OS通知・メール送信、既読・スヌーズ保存、重複抑止の永続化 |
| Docker | CLI/GUI の runtime / test イメージ、compose、CI ビルド、GUI の loopback 公開、OCI ラベル | マルチアーキテクチャ、講義パイプライン対応 |
| リリース | `v*` タグでの version 検証、test 実行、GHCR 公開 workflow | GHCR への実公開、GitHub Release 作成、署名 |
| ログ | ファイル出力 | 構造化ログ、個人情報マスキング、ジョブ相関 ID |

## 5. 未実装

### University

- 解答履歴・正答率に基づく苦手分野分析
- 問題の編集・共有・PDF/画像取り込み
- 通知の外部配信、既読・スヌーズ、配信履歴
- GPA・単位数管理
- レポート進捗
- シラバス解析、Moodle 連携

### その他

- Main Agent の複数ステップ分解、長期記憶、LLM意図判定
- Daily Assistant の筋トレ予定・開発Issue・目標データ連携
- Focus の OS 権限/API 確認後のアプリ強制制限、GUI、通知/計画連携
- Multi-Agent の GUI 拡張・LLM 意見生成
- Approval-first Write foundation、認証、Low/Medium/High 書き込み
- Coding Agent の LLMコード生成、自動commit/push/PR、複数パッチ
- GHCR への実公開、マルチアーキテクチャ配布、イメージ署名
- GUI からの書き込み実装、認証（設計は `docs/approval_first_gui_write.md`）

## 6. 運用状況（調査時点）

- 2026-12-14 21:43 JST 時点で launchd サービス `com.ryotaos.downloads-watcher` は稼働中（pid 18116）。
- OS 講義動画の処理は完了。科目判定できない DB 講義 2 本は `NEEDS_REVIEW`。
- ジョブは DONE 25 / FAILED 0 / NEEDS_REVIEW 2（合計 27）。
- 旧 FD リークで FAILED になった 1 本は attempts 2 で再試行し DONE。
- 停止時に CONVERTING で残った 1 本も再開し DONE。
- 既存の講義音声・文字起こし・原動画の削除・上書きは行っていない。
- 中断した変換の一時 `.part.m4a` が 1 件残存（生成物ではない）。

処理は 1 本ずつ順番に行われ、文字起こしには講義長に応じた時間がかかる。
正確な進捗は `python -m ryotaos jobs list` とログで確認する。

## 7. 既知の制約・リスク

1. 文字起こし品質は音声・モデルに依存する。固有名詞の誤認識があり得る。
2. 要約・問題生成に外部 LLM を使う場合、費用・プライバシー・再現性の課題がある。初期実装はローカル決定論を優先する。
3. Watcher はポーリング方式。イベント即時性は fswatch より劣る。
4. 完了判定はヒューリスティック。処理前の ffprobe 検証で補う。
5. ジョブの自動リトライと同時実行制御は未実装。
6. `courses.json` の `Tp` パターンは設定依存。別科目の可能性がある場合は見直しが必要。
7. Skill Registry と Main Agent の単一ステップ実行は実装済み。既存 Skill の移行、複数ステップ分解、長期記憶は未完了。
8. 学習データのスキーマは `user_version` で管理（現在 v3）。保存期間は未決定。バックアップ・復元は `backup` CLI と `docs/backup_recovery.md` の方針で運用する。
9. SQLite 接続リークは修正済み。長時間稼働の FD 監視を継続する。
10. 学習データを含む SQLite のバックアップ・検証・復元・保持管理は `backup` CLI で行える（`docs/backup_recovery.md`）。定期自動実行・クラウド同期・暗号化は未実装。
11. 就活データは個人情報を含む。`career.db` はローカルのみで、外部送信は行わない。保存期間は未決定。バックアップはローカルの `backup` CLI 対象。
12. Main Agent の意図判定はキーワードベース。表現によっては未対応・誤判定があり得るため、`agent route` で事前確認できる。削除・外部送信・任意シェル実行は行わない。
13. Knowledge の PDF 取り込みは `pdftotext`（poppler）に依存する。要約は抽出的で意味理解に基づかない。FTS5 trigram は短い語を LIKE で補う。個人データはローカルのみで外部送信しない。
14. Coding Agent は dry-run が既定で、コード生成・commit/push/PR/merge は行わない。`--test` は任意コマンドを実行するため、信頼できるコマンドのみ指定する。パッチ適用後のテスト失敗時は変更が worktree に残る。
15. GUI は既定で読み取り専用で、loopback bind と Host 制限を行う。書き込みは明示フラグ（`--enable-dry-run` / `--enable-focus-write` / `--enable-domain-write` など）と認証・CSRF・承認フローを経由した場合のみ有効で、`0.0.0.0` など外部公開は拒否する。データはローカルのみ。ダッシュボードは個人データの表示範囲を広げるため、loopback 限定を維持する。
16. Docker の GUI はコンテナ内で `0.0.0.0` に bind するが、ホスト公開は `127.0.0.1` に限定し、Host ヘッダー制限も維持する。講義パイプライン（mlx-whisper / ffmpeg）と `gh` はイメージに含まない。UID/GID が合わない場合、bind mount の書き込みに失敗する。
17. コンテナは read-only root のため、将来 `/app` や `/home` へ書き込む機能を追加する場合は compose の tmpfs / volume 調整が必要。
18. Approval-first GUI Write は Phase 1 と Phase 2A〜2E、ドメイン書き込みを実装済み（`docs/approval_first_gui_write.md` / `docs/approval_first_gui_write_review.md`）。`--enable-domain-write`（loopback 限定）で学習記録・学習TODO・学習計画・筋トレ種目/セット・就活TODO・知識ソース・Focus 操作を承認後に実行できる。Highリスク操作（削除・一括更新・上書き・マイグレーション等）・外部公開は未実装・ユーザー承認が必要。Agent Control Center（`docs/agent_control_center.md`）は読み取り専用で、停止・再開は承認フロー経由とする設計のみ。
19. リリースは `v*` タグ push で GHCR へ公開される。タグ作成前に version / pyproject / Dockerfile の一致とテストを確認する。イメージは linux/amd64 のみで、GHCR の公開範囲は GitHub Packages 設定に依存する。
20. Exam Generator はノートの定義・箇条書き・強調語と過去問の Q/A のみを材料にする。解答履歴を保存しないため、弱点候補は学習記録・期限・計画不足・出題タグに基づく。正答率分析は未実装。
21. Smart Notifications はアプリ内の通知候補のみで、OS通知・メール送信・外部API配信・既読/スヌーズ保存は行わない。通知は毎回既存DBから再計算する。
22. Agent Control Center はBenchmark実測値（モデル・タスク別成功率、平均実行時間、修正回数、メモリ、失敗分類）とMulti-Agent Reviewあり/なしのA/B比較を読み取り専用で表示し、 Agent 別実行履歴・Skill 呼び出し履歴・エラー分類・実行時間・Tool Calling 成功率・モデル使用状況（トークン・推論時間）・自律開発タスク/レビュー/テスト/再試行/高リスク承認状況を読み取り専用で表示する（`docs/agent_control_center.md`）。停止・再開・承認実行は行わない。
23. Multi-Agent Company は Phase 1（役職レジストリ）、Phase 2（決定論的レビュー、`docs/multi_agent_review.md`）、Phase 3（Meeting Orchestrator、`docs/meeting_orchestrator.md`）、Phase 4（Coding Agent 連携、`docs/multi_agent_coding.md`）を実装済み。会議は決定論的ルールで、役職数・呼び出し数・時間の上限と高リスク停止を持ち、出力は実行不可・未承認の提案のみ。GUI 拡張・LLM による意見生成は未実装。CEO を含むどの役職も安全ルールを無効化できない。設計意見・レビューはルール判定で、LLM の意味理解は行わない。同一実行の8役職意見は独立検証ではないとメタデータで明示し、意見の相違は `disagreements` に記録する。
24. Local LLM Provider は Ollama の loopback 接続のみ（`docs/local_llm_provider.md` / `docs/model_evaluation.md`）。有料 API への自動フォールバックはない。24GB 環境では `qwen2.5-coder:14b` を主候補とし、32B はメモリ不足のため未評価。
25. Local Coding Agent は `data/workspace` 配下の小〜中規模タスク向け（`docs/local_coding_agent.md`）。`qwen2.5-coder:14b` で hello.py + pytest の生成・実行・完了を実機確認済み。自然言語からの要件定義、Multi-Agent Review 連携、8役職の設計レビュー連携、PR 提案（未実行・承認必須）、複数モデル比較に対応。実行品質改善として `final` の終了応答化、登録済み Tool のみの実行、完了検証（差分・必須ファイル・テスト・公開 API 互換・既存テスト不変）、Step Budget と進捗要約、未見 holdout 評価（`--suite unseen`）を追加した（`docs/execution_quality.md`）。Web アプリ全体の生成・GUI 実行・会議連携は未実装。
26. Web App Generator は TODO アプリ限定のテンプレート MVP（`docs/web_app_generator.md` / `docs/web_app_generator_e2e.md`）。出力は `data/workspace` 配下に閉じ、秘密情報・`.env` を生成せず、commit/push は行わない。E2E はローカルで backend/frontend/Compose を確認済み。認証・マイグレーション・本番デプロイ・任意アプリ種別・GUI 連携は未実装。生成アプリの `npm audit` は開発依存で脆弱性を報告するため、`npm audit fix --force` は未適用。
27. Focus System は Phase 1〜4 を実装済み（`docs/focus_system.md` / `docs/focus_gui.md` / `docs/focus_adaptive.md` / `docs/focus_experiment.md`）。目標・集中セッション・中断・振り返り・アプリ使用ログ・Adaptive 提案（承認後のみ適用）・Experiment 比較（非断定）・Study 連携（完了確認後のみ履歴更新、未完了繰越）を `data/focus.db` にローカル保存する（`docs/focus_study_integration.md`）。強制アプリ制限は macOS の Screen Time/FamilyControls 等の権限・API 制約を調査済みで、実装しない（`docs/macos_app_restriction.md`）。将来実装する場合は別 Issue・ユーザー承認・緊急解除手段・OS 回避禁止が必須。外部送信・LLM・有料 API は使わない。
29. iPhone PWA 対応（`docs/pwa_iphone.md`）で manifest、Service Worker、アイコン、モバイル向け CSS を追加し、`gui --readiness` で接続準備を確認できる。Service Worker は個人データを含むページ・`/write`・API をキャッシュせず、ナビゲーション到達不能時のみ 503 の再起動案内ページを返す。`/sw.js` レスポンスのみ同一オリジン fetch 用に `connect-src 'self'` を許可する。承認フローのログインは最大30日の永続 HttpOnly Cookie で保持する。外部公開・LAN 公開・公開設定の自動変更は行わず、公開設定はユーザーが管理する。HTTPS / セッション / Mac スリープ / 外部公開ゲートは同 docs に記載。

30. Coding Agent E2E（`docs/coding_agent_e2e.md`）で自然言語から TODO Web アプリの要件定義・生成・Local Coding Agent 確認・backend/frontend テスト・loopback 起動/CRUD smoke まで検証できる。専用ワークスペースのみ使用し、既存プロジェクトや既存 DB は変更しない。commit/push/PR は行わない。

31. Personal Insights（`docs/personal_insights.md`）は学習・集中・筋トレ・就活の既存分析を横断し、実測値の件数・数値を根拠に決定論的な提案を返す読み取り専用分析。DB未作成時は作成せず、データ不足・分析不可を明示する。因果関係や心理状態は推定しない。CLI `insights` から利用できる。

32. Daily Assistant は Personal Insights の直近14日分析を読み取り専用で取り込み、推奨集中時間（集中記録の平均）、根拠付き改善提案、データ不足を表示する。データがないドメインは提案・傾向の根拠にせず、予定の自動変更も行わない。

33. Behavior Analysis（`docs/behavior_analysis.md`）は学習・集中ログから10項目の行動指標を読み取り専用で集計する。少量データでは傾向を断定せず、アプリ利用は用途確認の質問を返し、同意が無効なアプリログは出力しない。中断後の復帰は一時停止・再開の代理指標であることを明示する。

34. Personal Improvement Loop（`docs/improvement_loop.md`）は行動分析から実測根拠付きの改善提案を `improvement.db` に生成し、PROPOSED / ACCEPTED / REJECTED / ACTIVE / COMPLETED / EVALUATED で管理する。採用・拒否・変更は `improvement.proposal.*` の Approval-first Write 経由のみで、CLI から直接変更しない。

35. Personal Improvement Experiments（`docs/improvement_loop.md`）は採用済み提案について開始前の同日照合期間の指標と交絡要因を保存し、実験期間中の実測値と比較する。両期間のサンプルが3件未満なら効果不明とし、結果は因果関係を証明しない。開始・終了・評価は `improvement.experiment.*` の Approval-first Write 経由のみ。

36. Adaptive Planning（`docs/improvement_loop.md`）は EVALUATED かつ期待方向と一致した実験結果だけから、1日の学習時間を1〜10分（10%相当、上限180分）増やす計画調整案を `plan_adjustments` に保存する。調整案生成では計画を変更せず、`improvement.plan.apply` / `reject` の Approval-first Write 経由のみで承認・適用し、適用時は既存 `replan` で新リビジョンを作成する。効果不明・不一致・古い計画状態は適用しない。

37. 自然言語改善連携（`docs/improvement_loop.md`）は読み取り専用 Skill `personal.improvement` と Main Agent ルーティングで改善分析・提案・実験・適応計画を参照する。自然言語の操作案は対象を明示IDまたは一意な候補から特定し、曖昧・対象なし・状態不正なら推測せず確認を返す。操作案作成時はDBを変更せず、スキーマ検証後に既存のプレビュー・承認・実行フローへ渡す。

38. 実利用ガイド（`docs/improvement_real_use.md`）は実データ記録から7日間の検証、GUI承認・実験・計画調整までの手順をまとめる。CLIの改善系 `agent ask` は日本語説明を表示し、Approval Centerは実際の書き込みモードと改善操作の対象・根拠を表示する。実データでの検証はドメインDBが未作成のため未実施であり、架空データで代替しない。

39. Autonomous Development Loop（`docs/autonomous_development.md`）は Issue / タスクから隔離 worktree・設計・実装・テスト・レビュー・PR 提案までを自動化し、commit / push / PR / CI / merge は high リスク承認（再認証 + 確認フレーズ + ワンタイムトークン）後のみ実行する。設計・コードレビューは決定論的ルールで、ローカル Ollama のみを使う。CI 失敗・タイムアウト・merge 不許可では merge しない。実行状況は Agent Control Center で読み取り専用表示する。実リポジトリへの push / merge を伴う実機検証は行っていない。

## 8. 更新ルール

- 機能 PR が main にマージされたら、この文書の「実装済み / 未実装」を更新する。
- 個人情報、絶対パス、実講義ファイル名、文字起こし本文を記載しない。
- 日付と基準コミットを更新する。
- 詳細な変更・テスト・PR・運用影響は `docs/development_log.md` に記録する。

34. ローカル LLM 役職レビュー（`docs/local_llm_role_review.md`）は参考情報であり、同一モデルを順次実行するため独立検証ではない。JSON Schema 検証・timeout・最大役職数・全体時間上限を設け、失敗時は決定論的意見へフォールバックする。決定論的承認必須を LLM が覆すことはなく、LLM の意見だけで品質ゲートを通過させない。有料 API・クラウドへの自動フォールバックは行わない。

- GUI App Builder: `/builder` で自然言語の要件から専用ワークスペースへWebアプリを生成し、画面構成・生成ファイル・テスト結果・auto-fix履歴・起動状態・エラー・承認待ちを表示する。既存ワークスペースは上書きせず、最新レポートを `data/builder/` に保存する。
