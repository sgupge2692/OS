# Improvement Issue Generator

`core/improvement_issues.py` は Failure Pattern Detection の結果から、GitHub Issue の
下書きを生成する読み取り専用モジュール。**GitHub へは自動作成しない。**

## 起動方法

```bash
.venv/bin/python -m ryotaos.cli agent improvements --json
.venv/bin/python -m ryotaos.cli agent improvements --days 30
```

## Issue 案に含める項目

- 概要（`overview`）と優先度（`priority` / `priority_reason`）
- 発生回数（`occurrence_count`）と関連 `trace_id`
- 再現条件（`reproduction_conditions`）
- 想定原因（`suspected_cause`）
- 改善案（`proposed_improvement`）
- 受け入れ条件（`acceptance_criteria`）

## 重複検出と安全確認

- `pattern_id`、`fingerprint`、正規化タイトルで既存 Issue 案との重複を検出する。
- 重複した下書きは `is_duplicate=true` と `duplicate_of` を持ち、`duplicates` に記録する。
- `github_creation_enabled=false`、`draft_only=true` を常に返す。
- 外部 API 呼び出し・GitHub への書き込み・ファイル/DB 作成は行わない。
