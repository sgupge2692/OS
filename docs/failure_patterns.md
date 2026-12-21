# Agent Failure Pattern Detection

`core/failure_patterns.py` は Execution Trace と Failure Learning のログから
繰り返し発生する失敗パターンを読み取り専用で検出する。

## 起動方法

```bash
.venv/bin/python -m ryotaos.cli agent patterns --json
.venv/bin/python -m ryotaos.cli agent patterns --days 30
```

## 検出パターン

- `repeated_tool_call`: 同一 Tool の連続反復（1 trace 内で 3 回以上）または重複呼び出しエラー
- `final_tool_misuse`: `final` を Tool として呼び出した記録
- `api_compatibility_violation`: 完了検証の公開 API 互換性違反
- `max_steps_reached`: `max_steps` 到達
- `completion_without_file_edit`: ファイル未変更のまま完了
- `test_failure_incomplete_fix`: テスト失敗後に修正が完了していない

各パターンは発生回数、関連 `trace_id`、モデル・状態の安全な例だけを含める。
Failure Learning の分類を再利用し、同じ `trace_id` の重複は 1 回として数える。
生のエラー文・ファイル内容・秘密情報は返さない。ログがなければ空の結果を返し、
ファイルや DB を作成しない。
