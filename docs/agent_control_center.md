# Agent Control Center（読み取り専用）

最終更新: 2026-12-21
Issue: #150 / #186 / #194 / #216 / #241

## 1. 目的

Agent と講義ジョブの稼働状況、承認待ち操作、実行履歴、エラーを1画面で確認できるようにする。
本フェーズは読み取り専用で、Agent の停止・再開、承認、設定変更は行わない。

## 2. 表示内容

| 区分 | 内容 | データソース |
|---|---|---|
| Agent 状態 | Main Agent / Coding Agent / Local Coding Agent / Downloads Watcher の状態・最終実行・Skill | `logs/agent_executions.jsonl`、`data/logs/coding_agent.jsonl`、git 状態、launchd 状態 |
| 実行中ジョブ | 変換・文字起こし・整理中の講義ジョブ | `data/jobs.db`（`mode=ro`） |
| 承認待ち | 操作 ID、種別、リスク、自律開発フラグ、状態、期限 | `data/gui_operations.db`（`mode=ro`） |
| Agent 実行分析 | Agent ごとの実行回数・成功・エラー・平均/p95/最大時間・最終状態・モデル | `logs/agent_executions.jsonl`、`data/logs/coding_agent.jsonl` |
| Skill 呼び出し履歴 | Skill ごとの呼び出し回数・エラー・平均時間・最終実行 | 同上 |
| Tool Calling 成功率 | Tool ごとの呼び出し・成功・失敗・成功率・平均時間 | `data/logs/coding_agent.jsonl` |
| モデル使用状況 | モデルごとの実行回数・エラー・平均時間・推論平均時間・トークン input/output/合計・最終状態 | `data/logs/coding_agent.jsonl` |
| 実行トレース | trace_id ごとの Tool 呼び出し、ファイル変更、テスト、Auto-fix、max_steps、完了判定、失敗原因、Security、トークン、モデル使用量、最新タイムライン | `data/logs/execution_traces.jsonl` |
| 実行中の自律開発タスク | 現在実行中・承認待ちのタスク、状態、工程、ブランチ、承認状態 | `data/logs/autonomous_development.jsonl`、`data/gui_operations.db` |
| 自律開発タスク履歴 | タスクごとの状態・工程・テスト結果・コードレビュー・再試行回数・工程別時間・トークン・承認 ID | 同上 |
| レビュー・意見の相違・Security | 設計/コードレビュー判定、承認要否、意見の相違観点、レビュー指摘、Security 指摘、merge 許可、承認状態 | 同上 |
| エラー分類 | timeout / connection / permission / validation / test_failure / llm など | 両ログのエラーとメッセージ |
| 実行履歴 | Main Agent / Local Coding Agent の直近実行 | 両ログ |
| エラー | Agent / Coding / Job / Approval の失敗・要確認 | 各ストアの読み取り |
| Multi-Agent 設計レビュー | 8役職の意見・根拠・懸念・代替案・リスク・承認要否、意見の相違、最終判断、独立検証でない旨 | `build_design_review`（決定論的・読み取り専用） |
| テスト結果 | Local Coding Agent 最新実行のテストコマンド・結果・終了コード | `data/logs/coding_agent.jsonl` |
| Agent Performance Dashboard | 最新Benchmarkのタスク/テスト成功率、Tool Calling、Security違反（未登録Tool・不正Toolと分離）、Auto-fix、トークン、平均実行/推論時間、モデルメモリピーク、プロセスRSS、Benchmark版・Toolプロンプト | `data/benchmark/*-report.json` |
| Benchmarkレポート一覧 | Benchmark版・Toolプロンプト・モデル別の課題成功率、テスト成功率、時間、修正回数、同一修正拒否、Auto-fix、Tool成功/合計、未登録/不正Tool、Security違反、トークン、メモリ、失敗分類 | 同上 |
| Benchmarkタスク別結果 | Benchmark版・Toolプロンプト・モデル・課題別の成功/失敗、実行/推論時間、修正回数、同一修正拒否、RSS/モデルメモリ、失敗分類、Tool成功/失敗、未登録/不正Tool、Security違反、トークン、テスト結果 | 同上 |
| 失敗分類 | 最新Benchmarkレポートの失敗分類別件数 | 同上 |
| Multi-Agent Review A/B比較 | A=Coding Agent単独とB=Multi-Agent Reviewありのテスト成功率、発見バグ、Security指摘、実装/推論時間、トークン、修正回数、Review指摘 | `data/workspace/*-ab-report.json` |
| 導線 | Approval Center / Audit Dashboard | 既存 `/write`、`/write/audit` |

承認待ちの payload や個人データ本文は表示しない。件数・ID・種別・状態・時刻・所要時間・モデル名に限定する。CLI では `ryotaos agent control [--json]` で同じ集計を確認できる。

### Multi-Agent 設計レビュー表示

`/control` にタスク入力フォームを追加し、`GET /control?task=...` で決定論的レビューをオンデマンド表示する（最大500文字）。

- 各エージェント（8役職）の評価・推奨・リスク・確信度・承認要否・根拠・懸念・代替案
- 意見の相違（`disagreements`）の観点・役職別の立場・要約
- 最終判断（`decision_label`）と承認要不要
- 承認待ち件数と既存 Approval Center（`/write`）への導線
- Local Coding Agent の最新テスト結果（コマンド・結果・終了コード）
- 独立検証ではない旨の注意書き

入力がない場合は案内のみ表示する。LLM・外部通信は使わず、既存の `build_design_review` を読み取り専用で呼び出すだけである。

### 自律開発タスク表示

`data/logs/autonomous_development.jsonl` と `data/gui_operations.db` を読み取り専用で集約し、
Autonomous Development Loop（`docs/autonomous_development.md`）の状況を表示する。

- 実行中・承認待ちタスクの一覧
- タスクごとの状態・工程・ブランチ・モデル・テスト結果
- コードレビュー判定、修正回数・重複呼び出し、工程別時間、トークン使用量
- 設計/コードレビューの承認要否、意見の相違観点、レビュー指摘、Security 指摘
- merge 許可、high リスク承認 ID・状態
- 承認待ち操作への `risk=high` / 自律開発フラグ表示

承認・実行・停止は行わない。承認は既存の Approval Center または CLI `code auto-approve` で行う。

### 実行トレース表示

`data/logs/execution_traces.jsonl` を読み取り専用で集約し、Coding Agent の実行根拠を表示する
（詳細は `docs/execution_trace.md`）。

- 実行トレース一覧: Trace ID、開始時刻、状態、モデル、タスク種別、実行時間、Step、Tool 呼び出し/失敗、
  変更ファイル数、テスト結果、Auto-fix 試行、Security 違反、トークン合計、失敗原因
- 最新トレースのタイムライン: TASK_STARTED / TOOL_CALLED / TOOL_COMPLETED / FILE_CHANGED /
  TEST_COMPLETED / AUTO_FIX_ATTEMPTED / STEP_LIMIT_REACHED / COMPLETION_VERIFIED /
  TASK_COMPLETED / TASK_FAILED
- 実行トレース モデル使用量: モデル別の実行数、失敗数、平均実行時間、トークン、推論時間、
  LLM 呼び出し回数、Security 違反
- ログが存在しない場合はファイルを作成せず空表示にする。破損 JSON・未知イベント・不正時刻は
  スキップし、既存の読み取り専用制約を維持する。
- Tool の生出力、ファイル本文、秘密情報、パスワード、絶対パスは保存・表示しない。
  ワークスペースや絶対パスはハッシュへ置換し、パスワード等の秘密情報パターンは再サニタイズする。

## 3. 安全設計

- 既存 SQLite は `mode=ro` と `PRAGMA query_only=ON` で読み取る。
- 存在しない DB は作成しない。
- ログ・DB・ファイル・外部サービスを変更しない。
- GUI は loopback bind と Host 制限を維持する。
- 承認待ちの詳細・承認・監査は既存のログイン付き Approval Center で行う。

## 4. 停止・再開の設計

停止・再開は Agent Control Center から直接実行しない。既存の Approval-first Write に操作として登録し、次の流れを必須にする。

1. 対象 Agent / ジョブ ID、現在状態、影響範囲をプレビューする。
2. リスクを `medium` 以上として明示承認を要求する。
3. 承認トークンは原子的に一度だけ消費する。
4. 実行直前に TOCTOU スナップショットを再確認する。
5. 実行結果とエラーを監査ハッシュチェーンに記録する。
6. 失敗・不明時は自動再試行せず、`EXECUTION_UNKNOWN` としてユーザー確認に回す。

将来の操作種別（未実装）:

| 操作 | リスク | 備考 |
|---|---|---|
| `agent.job.stop` | medium | 実行中ジョブを安全に停止。出力は削除しない。 |
| `agent.job.resume` | medium | 停止済みジョブを再開。二重実行を防ぐ。 |
| `agent.watcher.pause` | medium | Watcher の新規検出のみ停止。既存データは変更しない。 |

認証変更、外部公開、破壊的データ操作、初回の書き込み有効化は引き続きユーザー承認必須とする。

## 5. 自動マージ条件

以下をすべて満たす場合のみ自動マージ対象にする。

- 表示のみで、ドメイン DB への書き込み・認証変更・外部通信を含まない。
- `ruff check .`、`pytest`、Docker test / compose smoke が成功する。
- 既存の loopback 制限と読み取り専用 API を維持する。

停止・再開の実行、認証変更、外部公開、破壊的データ操作は自動マージ対象外とし、ユーザー承認を必須にする。

## 5.1 テスト

```bash
python -m pytest tests/test_agent_control.py tests/test_gui_server.py tests/test_autonomous_control.py tests/test_agent_execution_trace.py
```

- `/control` の Multi-Agent セクション・未入力時の案内
- タスク入力時の意見・根拠・懸念・代替案・意見の相違・最終判断・承認待ち・テスト結果
- 読み取り専用・CSP・既存 Control Center 集計の維持
- 自律開発タスク・レビュー・意見の相違・テスト・再試行・時間・トークン・高リスク承認状態の集約と表示
- 実行トレースの正常・失敗・max_steps・完了未達・同時実行・破損ログ・秘密情報防止・DB未作成

## 6. 非目標

- Agent の実際の停止・再開
- 複数 Agent の会議・役職管理
- 認証方式の変更
- 外部公開
- モバイル PWA 対応（別 Issue）
- Local Coding Agent の実行・停止操作（本 Issue では実行ログの読み取り分析のみ）


### Agent Performance Dashboard（Benchmark・A/B比較）

`/control` に読み取り専用で以下を表示する。

- 最新Benchmarkレポートのカード（タスク成功率、テスト成功率、Tool Calling成功率、Auto-fix成功/試行、Security違反、トークン合計、平均実行時間、モデルメモリピーク）
- Benchmarkレポート履歴（Benchmark版、Toolプロンプト、モデル、タスク成功、テスト成功率、平均実行/推論時間、修正回数、同一修正拒否、Auto-fix、プロセスRSS、モデルメモリ/VRAM、Tool成功率・成功/合計、未登録/不正Tool、Security違反、トークン、失敗分類）
- 最新レポートのモデル・タスク別結果と失敗分類件数
- 既存A/B評価レポートの履歴（A→Bのテスト成功率、発見バグ、Security指摘、実装時間、トークン、修正回数、BのReview指摘数）
- 最新A/Bレポートの指標比較（A: Reviewなし / B: Reviewあり / 差分 B-A）

レポートは `data/benchmark/*-report.json` と `data/workspace/*-ab-report.json` を新しい順に最大10件読み取る。ファイルが存在しない場合は「データはありません」を表示し、破損JSONはスキップしてエラー一覧に残す。値の推測補完や書き込みは行わない。

## Agent Reliability Dashboard

`/control` に Execution Trace と Failure Learning を統合した読み取り専用の
Reliability Dashboard を表示する（`control_center` の `reliability` キー）。

- 直近 7 日 / 30 日のタスク成功率・失敗率、Tool 成功率、未登録 Tool 率、
  max_steps 到達率、Auto-fix 成功率、完了検証失敗率、平均実行時間、平均トークン
- エラー分類別件数とモデル別比較
- 失敗パターン検出結果
- 改善 Issue 候補（下書きのみ、GitHub 自動作成は無効）
- 過去の改善検証結果（`data/logs/improvement_verifications.jsonl` があれば表示）

既存データは読み取り専用で、ログ・DB・外部サービスを作成または変更しない。
