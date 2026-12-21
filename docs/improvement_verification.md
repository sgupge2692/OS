# Improvement Verification

`core/improvement_verification.py` は改善前後の Benchmark レポートを比較し、
条件が一致する場合だけ改善効果を判定する読み取り専用モジュール。

## 起動方法

```bash
.venv/bin/python -m ryotaos.cli agent verify --pre pre.json --post post.json
.venv/bin/python -m ryotaos.cli agent verify --pre pre.json --post post.json \
  --improvement-id imp-1 --title "改善" --save --json
```

`--save` を明示した場合だけ `data/logs/improvement_verifications.jsonl` へ追記し、
`/control` の Agent Reliability Dashboard の「過去の改善結果」に表示する。

## 比較する条件

- Benchmark version
- モデル
- Tool Prompt profile
- コンテキスト長（`conditions.model_details.context_length` 等）
- 実行条件（suite、max_steps、max_fixes、timeout_sec、isolated_workspaces、
  verification、dependency_profile、case_ids）

条件が 1 つでも異なる場合は直接比較せず、`conditions_match=false`、
`effect=unknown`、`confirmed=false`、差分 `null` を返す。

## 比較する指標

- テスト成功率（タスク成功率も参考値として返す）
- Security 違反数
- トークン合計
- 平均・合計実行時間

条件一致かつテスト成功率が取得できる場合のみ
`improved` / `regressed` / `no_change` を判定する。指標不足時は `unknown`（効果不明）。
Security 違反が増加した場合はテスト成功率に関わらず `regressed` とする。
外部 API 呼び出し・GitHub Issue 作成・既存データ変更は行わない。
