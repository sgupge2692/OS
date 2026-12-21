# Coding Agent 実行品質改善（Tool Protocol / Completion Verification / Contract / Step Budget）

最終更新: 2026-12-21

LLM の自己申告に依存せず、Coding Agent の Tool 呼び出し・完了条件・公開契約・
ステップ予算を決定的に検証する。新規の有料 API・外部送信・安全ルールの緩和は行わない。

## Phase 1: Tool Protocol

- Tool Registry の登録名を実行可能な Tool の唯一の一覧とする。
- `final` は Tool ではなく終了応答として扱う。`{"tool": "final", "arguments": ...}` や
  native tool call の `final` も終了応答へ正規化し、`unknown_tool` として数えない。
- 未登録 Tool の同一呼び出し（Tool 名 + 正規化引数）は 2 回目以降 Registry へ渡さず
  `duplicate_invalid_call` として拒否する。`repeated_invalid_calls` を記録する。
- 未登録 Tool・不正引数は最大 3 回の安全な再生成上限を維持する。
- 再生成プロンプトには利用可能 Tool 名・JSON Schema・残りステップ・再計画方針を含める。

## Phase 2: Completion Verification

`core/completion_verification.py` が `final` のたびに独立検証する。

- 開始前後のワークスペース差分（追加・変更・削除）。変更が必要なタスクで差分がなければ拒否。
- 公開プロンプト・公開受け入れ条件に明示された必須ファイルの存在。
- テストが必要なタスク（pytest 指定、テストファイル/テストコマンド検出）では、最新テストが成功していること。
- 公開 API 互換性と既存テスト不変性。
- 公開受け入れ条件のうち、追加・抽出シンボルなど決定論的に確認できる項目。
- 未達時は `completion_rejections` に理由を記録し、`final` を完了にせず不足条件を返して続行する。
- 結果・ログ・Benchmark レポートに `completion_verification`、`completion_rejections` を保存する。
- ファイル内容・秘密情報・hidden test の詳細は検証結果へ含めない。

## Phase 3: Contract Preservation

- `core/api_contract.py` は公開関数・公開クラス・メソッドの名前、引数、戻り値注釈に加え、
  関数/メソッド本体で送出する例外型（`raises`）を AST で抽出して比較する。
- 例外型の削除・変更は破壊的変更として `breaking_changes` に記録する。
- 既存テストは SHA-256 で保護し、変更・削除された場合は完了を拒否して承認要求を記録する。
- リファクタ等で公開 API 互換性が必要なタスクでは、破壊的変更時に `incomplete` と
  `public_api_breaking_change` 承認要求を記録する。

## Phase 4: Step Budget

`core/step_budget.py` と Agent ループでステップ上限を管理する。

- 各ステップで `used_steps` / `remaining_steps` / `max_steps` を記録する。
- 中間・終盤のチェックポイントで進捗（変更ファイル・最新テスト・修正回数）を要約し、
  探索を増やさず不足作業へ絞るよう再計画を促す。
- 重複呼び出し・不正 Tool・テスト失敗・完了検証失敗・承認待ちを再計画イベントとして記録する。
- メッセージ数が上限を超えた場合は、先頭の system/user と進捗要約を保持して古い履歴を圧縮する。
- `step_budget` に checkpoints / replans / replan_events / context_summaries を保存する。
- 最大ステップ数を超えて LLM 呼び出し・Tool 実行を行わない。

## Phase 5: Evaluation

- 既存 Benchmark v2（8課題、`suite=core`）で回帰確認する。
- `services/agent_unseen_benchmark.py` に未見 holdout 4課題（`suite=unseen`）を追加した。
  `python3 -m ryotaos code benchmark --suite unseen --list` で一覧を確認できる。
- 改善前後は同一モデル・同一上限・同一プロンプトで core と unseen を比較し、
  課題成功率、テスト成功率、Tool 成功率、未登録 Tool、Security、修正回数、トークン、
  実行時間、完了検証拒否、再計画回数、最大ステップ到達率を並べる。
- Benchmark 版・suite が異なる結果は直接比較せず、版と suite を明示する。

詳細な比較結果は `data/benchmark/` のレポートと `docs/benchmark_history.md` に追記する。

## Phase 6: Execution Trace

Coding Agent の実行過程を `trace_id` 単位で可視化し、失敗原因と完了判定の根拠を
Agent Control Center で読み取り専用表示する（詳細は `docs/execution_trace.md`）。

- `core/execution_trace.py` に allowlist 付きの `ExecutionTraceRecorder` を実装し、
  `data/logs/execution_traces.jsonl` へ追記する。trace_id は実行ごとに uuid4 ベースで一意にする。
- 記録イベントは `TASK_STARTED`, `TOOL_CALLED`, `TOOL_COMPLETED`, `FILE_CHANGED`,
  `TEST_COMPLETED`, `AUTO_FIX_ATTEMPTED`, `STEP_LIMIT_REACHED`, `COMPLETION_VERIFIED`,
  `TASK_COMPLETED`, `TASK_FAILED`。
- Tool の生出力、ファイル本文、秘密情報、パスワード、絶対パスは保存しない。
  読み取り時にも allowlist とサニタイズを再適用し、破損行はスキップする。
- `control_center` に `execution_traces` / `execution_trace_models` / `execution_trace_meta` を追加し、
  `/control` に実行トレース一覧、最新タイムライン、モデル使用量を表示する。
- 既存 714 テストを維持し、正常・Tool 失敗・不正 Tool・Auto-fix 失敗・max_steps・完了未達・
  同時実行・破損ログ・秘密情報混入防止・DB未作成時の読み取りを `tests/test_agent_execution_trace.py` で検証する。
