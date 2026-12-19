# Failure Learning

Coding Agent の失敗実行を分類・保存し、次回の同種タスクへ安全な対策だけをプロンプト追加する仕組み。

## 目的

- 同じ失敗（テスト失敗、修正上限、Tool エラー等）の繰り返しを減らす
- 成功・失敗の傾向をローカル JSONL に残し、CLI で確認できるようにする
- 安全ルール・権限・承認ゲート・ワークスペース制限は一切緩和しない

## 失敗分類

`security_rejected` / `timeout` / `context_insufficient` / `git_error` / `file_path_error` / `invalid_code` / `llm_error` / `fix_limit` / `test_failure` / `repeated_operation` / `tool_error` / `max_steps` / `requirement_unclear` / `other`。

指定された対象との対応:

| 対象 | 分類 |
|---|---|
| Tool Calling 失敗 | `tool_error` |
| 同一操作の繰り返し | `repeated_operation` |
| テスト失敗 | `test_failure` |
| 不正なコード生成 | `invalid_code` |
| ファイルパスの誤り | `file_path_error` |
| Git 操作失敗 | `git_error` |
| タイムアウト | `timeout` |
| コンテキスト不足 | `context_insufficient` |

分類は `status != completed` またはテスト失敗の結果に対して行う。セキュリティ違反・拒否は常に最優先で `security_rejected` とし、同じ失敗を別手段で回避することを促さない。

## 記録内容

`data/logs/failure_learning.jsonl` に以下を保存する。

- 日時、タスク種別、失敗分類、モデル
- タスクの正規化指紋（平文タスクの復元用ではない）と短い概要
- status、steps、fixes、duplicate_calls
- サニタイズ済みエラー（最大3件）と Tool エラー（最大3件）

秘密情報パターン（API キー・パスワード・Bearer・`sk-...` 等）は `[REDACTED]` に置換し、Tool 引数のファイル内容は保存しない。書き込み失敗は Agent の実行結果を壊さない。

## 次回実行への適用

`LocalCodingAgent` に `failure_learning_file` が渡された場合、実行前に同じタスク種別の失敗履歴を集計する。

- 件数上位2分類の**固定ガイダンス**だけを system message として追加する
- 過去の生のタスク文・エラー文・Tool 出力はプロンプトへ入れない
- ガイダンスは「安全ルールを変更しない」と明示し、`weakens_rules=false` / `raw_content_excluded=true` を返す
- JSONL が無い・壊れている場合は学習なしで通常実行する
- `code agent` と `code auto` は `data/logs/failure_learning.jsonl` を自動利用する
- `code benchmark` / `code ab-eval` / `code e2e` は固定条件の比較・検証のため学習を適用しない

## CLI

```bash
python3 -m ryotaos code failures
python3 -m ryotaos code failures --task "pytest の失敗を修正する" --json
```

`--task` を渡すと、そのタスク種別で次回適用される対策をプレビューできる。`--limit` で最近の表示件数を変更できる。
