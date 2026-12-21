# Coding Agent 実行トレース（Execution Trace）

最終更新: 2026-12-21
Issue: #241

## 1. 目的

Coding Agent の実行過程を `trace_id` 単位で記録し、Agent Control Center（`/control`）で
失敗原因・Tool 呼び出し・ファイル変更・テスト・Auto-fix・max_steps・完了判定の根拠を
読み取り専用で確認できるようにする。

## 2. 記録方式

- 新規 `core/execution_trace.py` に `ExecutionTraceRecorder` と allowlist を実装する。
- `LocalCodingAgent` の 1 実行ごとに `uuid4` ベースの一意な `trace_id` を付与する。
- イベントは `data/logs/execution_traces.jsonl` へ 1 行 1 JSON で追記する。
  生成には `log_file` または明示的な `trace_file` を使い、指定がなければメモリ内のみ保持する。
- 既存の `JobStore` は講義ジョブ用 DB のため使わない。既存監査ログと同じ JSONL 方式にして、
  読み取り時に DB やディレクトリを作成しない。
- 書き込みはプロセス内ロックで行い、同時実行でも trace ごとに独立して集約できる。

## 3. イベント

| イベント | 主な安全項目 |
|---|---|
| `TASK_STARTED` | モデル、匿名化ワークスペース、タスク種別、最大ステップ、最大修正回数、Toolプロンプト、Failure Learning適用有無 |
| `TOOL_CALLED` | Tool 名、ステップ、自動テスト有無 |
| `TOOL_COMPLETED` | Tool 名、成否、実行時間、エラーコード、エラー分類、Security 違反有無 |
| `FILE_CHANGED` | 相対パス、Tool 名、ステップ、変更ファイル数 |
| `TEST_COMPLETED` | 手動/自動、成否、結果種別、終了コード、成功数、失敗数 |
| `AUTO_FIX_ATTEMPTED` | 試行回数、上限、失敗テスト数、再試行/上限到達 |
| `STEP_LIMIT_REACHED` | 理由（max_steps / completion_verification）、最大・使用・残りステップ |
| `COMPLETION_VERIFIED` | 判定、未達理由、却下回数、API互換、既存テスト不変、残りステップ |
| `TASK_COMPLETED` / `TASK_FAILED` | 状態、モデル、実行時間、失敗分類、ステップ、変更数、テスト数、修正回数、トークン、推論時間、LLM呼び出し、Security/不正Tool数、エラーコード |

## 4. セキュリティ制約

保存するのは上記 allowlist の項目のみで、以下は保存・表示しない。

- Tool の生出力、ファイル本文、プロンプト・応答本文
- API キー、パスワード、秘密情報、個人データ
- 絶対パス・ワークスペース外パス（SHA-256 の短いハッシュに置換）

読み取り時にも `normalize_event` で allowlist を再適用し、秘密情報パターンを再サニタイズする。
破損 JSON、未知イベント、不正時刻はスキップし、読み取りで例外にしない。
GUI は既存のエスケープ経由で HTML を生成し、`/control` の読み取り専用制約を維持する。

## 5. 表示

Agent Control Center に以下を追加する。

- 実行トレース一覧: Trace ID、開始、状態、モデル、タスク種別、実行時間、Step、Tool 回数/失敗、
  変更ファイル数、テスト結果、Auto-fix 試行、Security 違反、トークン合計、失敗原因
- 最新トレースのタイムライン: 時刻、イベント、安全化済みの詳細
- 実行トレース モデル使用量: モデル別の実行数、失敗数、平均実行時間、トークン、推論時間、
  LLM 呼び出し回数、Security 違反

CLI では `ryotaos agent control [--json]` から同じ集計を確認できる。

## 6. テスト

`tests/test_agent_execution_trace.py` で以下を確認する。

- 正常実行、Tool 失敗、不正 Tool、Auto-fix 失敗、max_steps 到達、完了条件未達
- 同時実行での一意な `trace_id` とログ非破損
- 破損ログのスキップと読み取り時の再サニタイズ
- 秘密情報・生出力・絶対パスがトレースおよび Control Center 出力へ漏れないこと
- ファイル・DB 未作成時の読み取りで副作用がないこと
- `/control` への実行トレース表示

## 7. 非目標

- Agent の停止・再開・実行操作
- 既存データの削除・破壊的 DB 変更
- 外部送信・有料 API・本番デプロイ
- 生の Tool 出力やモデル入出力の保存
