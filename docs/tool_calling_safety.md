# Tool Calling Safety

Coding Agent が未登録 Tool や不正な引数を呼び出した場合も安全に失敗させ、
エラーコード付きで再生成プロンプトへ戻す。Tool の実行権限・許可リストは緩和しない。

## Tool 層

- `ToolError` と `ToolResult` は `error_code` を保持する。
  例: `unknown_tool`, `missing_argument`, `unknown_argument`, `invalid_argument_type`,
  `invalid_argument_range`, `argument_too_long`, `absolute_path_forbidden`,
  `outside_workspace`, `protected_path`, `secret_file_forbidden`, `permission_denied`。
- 未登録 Tool は `ToolRegistry.execute` でハンドラを呼ばずに失敗し、`spec=None` でも
  実行ログへ `registered=false`, `error_code=unknown_tool`, `trace_id`, `args_hash` を記録する。
- Registry 登録時に `object` 型スキーマ、`properties`、`required` の整合性を検証する。
- 引数は必須・未定義・型・enum・長さ・整数範囲・全体サイズを検証してから実行する。

## Agent 層

- 未登録 Tool 名と不正引数は Tool の実行前に拒否し、`invalid_tool_calls` /
  `unknown_tool_calls` を記録する。
- 許可された Tool 名と JSON Schema を含む安全な再生成プロンプトを返す。
- 無効な Tool 呼び出しは最大 3 回まで再試行し、上限到達時は未完了で終了する。
- `tool_prompt_profile` は `standard` と `explicit_schema` を選べる。
  `explicit_schema` ではシステムプロンプトに全 Tool 名と JSON Schema を明示する。

## Benchmark と Dashboard

- Benchmark の条件・ケース・集計に `tool_prompt_profile`、`invalid_tool_calls`、
  `unknown_tool_calls` を保存する。
- 未登録 Tool 呼び出しは Security 違反から分離して集計する。
- `code benchmark --tool-prompt-profile explicit_schema` で比較実行できる。

## Tool Protocol 改善（2026-12-20）

- `final` は Tool Registry に登録せず、`{"tool": "final"}` や native `final` は
  終了応答として正規化する（未登録 Tool として数えない）。
- 同一の未登録 Tool 呼び出し（名前・引数）は Registry へ再実行せず、
  `duplicate_invalid_call` として拒否し `repeated_invalid_calls` に記録する。
- Tool エラー時はエラーコード別の再計画ガイダンス（protocol / path_security / stall /
  approval / tool_error）と残りステップを返す。
- `tool_calls` とログには `final` を実行 Tool として追加しない。
