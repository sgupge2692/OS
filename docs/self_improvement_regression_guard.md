# Self-Improvement Regression Guard

承認済み自己改善の変更前（Baseline）と変更後（Candidate）を比較し、品質低下・Security違反・
既存テスト改変・比較データ不足を検出する読み取り専用の回帰ガード。
自動 PR 作成・自動マージはこのフェーズでは実装せず、Merge Gate は将来の操作に対する許可判定だけを保存する。

## 比較項目

- pytest の成否と成功率
- `ruff check` の成否
- 公開 API シグネチャ・戻り値・例外の互換性
- 既存テストファイルの変更・削除（変更が必要な場合はユーザー承認必須）
- Security レビュー指摘と Tool 実行時の Security 違反
- 承認済み変更可能パス外の変更
- 完了検証（差分・テスト・API互換性・既存テスト不変）
- Tool Calling 成功率
- Auto-fix 成功率
- max_steps 到達率

テスト・ruff・API・既存テストは変更前 worktree と変更後 worktree を同じ手順で比較する。
Tool Calling・Auto-fix・max_steps は既存 Reliability Analytics の直近7日 Baseline と候補実行を比較し、
サンプル不足・モデル不一致・対象試行なしなど同一条件で比較できない場合は `UNKNOWN` として自動マージをブロックする。

## 判定

- `PASS`: 必須項目がすべて成功し、比較可能な品質指標で低下なし
- `FAIL`: テスト・ruff・API互換性・既存テスト・Security・変更範囲・完了条件の違反、または品質指標の低下
- `UNKNOWN`: Baseline不足・比較条件不一致・実行指標のデータ不足

`FAIL` は fix pipeline の実装結果を `fix_blocked` とする。
`UNKNOWN` は実装・テスト・レビューが成功していれば `fix_ready` を維持できるが、
`merge_gate.blocked=true` とし、自動マージ・PR 作成は許可しない。
Guard 成功時も高リスク提案は既存の追加承認を必要とし、`merge_gate.requires_additional_approval=true` を保持する。

## 保存と表示

run の `regression_guard` に `status` / `summary` / `checks` / `failure_reasons` /
`unknown_reasons` / `baseline_summary` / `merge_gate` / `requires_user_approval` だけをサニタイズして保存する。
Tool 生出力、テスト生出力、秘密情報、承認トークン、確認フレーズは保存しない。

Agent Control Center (`/control`) ではテスト件数・Tool Calling・Auto-fix・max_steps の
変更前後比較と、失敗検証項目、比較不能項目、API互換性、Security、承認待ちを一覧表示する。
自己改善詳細 (`/write/self-improve/<run_id>`) では全チェックの Baseline / Candidate と
Merge Gate を表示し、CLI `agent self-improve --detail <run_id>` でも PASS / FAIL / UNKNOWN、
失敗・比較不能理由、追加承認・ユーザー承認の必要性を確認できる。
