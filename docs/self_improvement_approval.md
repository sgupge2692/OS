# Self-Improvement Approval Integration

Self-Improvement Orchestrator が生成した改善提案を、既存の Approval-first
Write（プレビュー・承認トークン・監査チェーン）経由で確認・採用・拒否する。
改善案の自動採用や未承認の実装開始は行わない。

## 確認できる項目

Approval Center と CLI 詳細表示では、改善 run から次の項目を確認できる。

- 問題概要 / 発生回数 / 関連 trace_id
- 推定原因 / 改善案 / リスク（レベル・理由）
- 受け入れ条件 / 想定変更範囲

## 操作種別

| 操作 | 種別 | リスク | 条件 |
|---|---|---|---|
| 採用 | `self_improve.accept` | low | `awaiting_approval` の run |
| 拒否 | `self_improve.reject` | low | `awaiting_approval` の run |
| 高リスク追加承認 | `self_improve.additional_approve` | high | 高リスク採用後、再認証 + 確認フレーズ |
| 承認済み実装 | `self_improve.fix_execute` | high | `ready_for_implementation`、追加承認完了、再認証 + 確認フレーズ |

すべての操作はプレビュー後に承認トークンを発行し、トークンは一回限り・期限付きで消費する。
承認操作の payload には `run_id`・`proposal_id`・`proposal_hash` を含め、実行時に
run 状態と提案指紋を再検証する（承認後の対象すり替えを拒否）。

## 状態遷移

- 通常リスク採用: `awaiting_approval` → `approved` → `ready_for_implementation`
- 拒否: `awaiting_approval` → `rejected`（後続 stage は `blocked`）
- 高リスク採用: `awaiting_approval` → `approved`（`additional_approval.status=pending`）
- 高リスク追加承認: `approved` → `ready_for_implementation`
- 承認済み実装: `ready_for_implementation` → `fix_running` → `fix_ready` / `fix_failed` / `fix_blocked`
- 高リスク判定: 提案の優先度・パターン severity が high、または高リスク語を含む場合

`--resume` は承認状態・判断・`additional_approval`・実装状態を変更しない。run 状態の
書き込みは `flock` と一時ファイル置換で排他・原子化し、破損 JSON は安全に失敗させる。

## CLI

```bash
# 改善提案の詳細確認
.venv/bin/python -m ryotaos.cli agent self-improve --detail <run_id> --json

# 通常リスクの採用・拒否（--confirm なしは確認のみ）
.venv/bin/python -m ryotaos.cli agent self-improve --accept <run_id> --confirm --json
.venv/bin/python -m ryotaos.cli agent self-improve --reject <run_id> --confirm --json

# 高リスク提案の追加承認依頼（確認フレーズを一度だけ表示）
.venv/bin/python -m ryotaos.cli agent self-improve --additional-request <run_id> --json
.venv/bin/python -m ryotaos.cli agent self-improve \
  --additional-approve <operation_id> --confirm-phrase <phrase> --reauth --confirm --json

# 承認済み改善の隔離 worktree 実装（確認フレーズを一度だけ表示）
.venv/bin/python -m ryotaos.cli agent self-improve --fix-request <run_id> --json
.venv/bin/python -m ryotaos.cli agent self-improve \
  --fix-approve <operation_id> --confirm-phrase <phrase> --reauth --confirm --json
```

## GUI

```bash
.venv/bin/python -m ryotaos.cli gui --enable-self-improvement-write
```

- `/write/self-improve`: 改善提案一覧
- `/write/self-improve/<run_id>`: 詳細確認、採用 / 拒否 / 高リスク追加承認依頼 / 承認済み実装依頼
- 高リスク操作の承認画面では確認フレーズ入力と再認証チェックを必須とする
- 書き込みモードは loopback 限定で、他の write フラグとは排他

## 安全境界

- 承認トークン・確認フレーズのハッシュ以外は操作 DB・run JSON・ログへ保存しない
- 拒否された run への採用・追加承認は拒否し、後続 stage を開始しない
- 本番デプロイ・外部公開・GitHub Issue 自動作成・有料 API・リリースは行わない
- 実装は隔離 worktree だけで行い、main の変更・commit / push / PR 作成 / merge は行わない
