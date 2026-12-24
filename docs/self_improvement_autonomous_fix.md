# Self-Improvement Autonomous Fix Pipeline

承認済みの自己改善提案を、既存の Coding Agent と隔離 Git worktree へ安全に引き渡し、
実装計画・実装・テスト・Auto-fix・Multi-Agent Review・結果保存までを自動化する。
このフェーズでは機能側の自動 PR 作成・自動 merge は行わない。

## 前提条件

すべてを満たさない限り実装を開始しない。

- 改善提案が承認済み (`ready_for_implementation`)
- `run_id` / `proposal_id` / `proposal_hash` が承認時と一致
- 承認トークンが有効で一回だけ消費される
- 高リスク提案は追加承認が `approved`
- run が拒否済み・実行中・実行済みではない
- 同時実行で排他できる

## 処理フロー

1. 承認済み run を `flock` で排他的に `fix_running` へ遷移
2. 決定論的要件分析で実装計画と受け入れ条件を生成
3. `main` から新しいブランチと隔離 worktree を作成
4. 許可パスと禁止操作を明示したタスクを Coding Agent に渡す
5. Coding Agent のテスト・Auto-fix 実行後、実際の変更ファイルを `git status` から取得
6. 変更ファイルが承認済みパス範囲内かを検証
7. 対象 worktree でテストを再実行
8. Multi-Agent Review と Security 判定を実行
9. Regression Guard で変更前後のテスト・ruff・公開API・既存テスト・Security・変更範囲・完了条件・信頼性指標を比較
10. サニタイズした結果だけを run に保存し、状態を遷移

## 状態と結果

- 実装成功: `fix_running` → `fix_ready`
- テスト失敗・Coding Agent 失敗: `fix_failed`
- 承認範囲外変更・レビュー未承認・Security 指摘・ユーザー承認要求: `fix_blocked`

保存する結果は次の項目だけに限定する。

- `run_id` / `proposal_id` / `trace_id`
- 実装状態 / 変更ファイル一覧
- テスト結果（成否・件数・returncode・実行時間）
- レビュー結果 / Security 判定
- 失敗理由 / 実行時間

Tool 生出力、テスト生出力、秘密情報、承認トークン、確認フレーズは保存しない。

## 操作と CLI

```bash
# 承認済み run の実装依頼（high リスク操作・確認フレーズを一度だけ表示）
.venv/bin/python -m ryotaos.cli agent self-improve --fix-request <run_id> --json

# 再認証 + 確認フレーズ + ワンタイムトークンで承認・実行
.venv/bin/python -m ryotaos.cli agent self-improve \
  --fix-approve <operation_id> --confirm-phrase <phrase> --reauth --confirm --json
```

GUI では `/write/self-improve/<run_id>` の「隔離 worktree で実装を依頼」から作成し、
通常の承認画面で再認証・確認フレーズを入力して実行する。

## 安全境界

- main・既存データを直接変更せず、専用 worktree と新規ブランチだけを使う
- 承認済み変更範囲外の変更を拒否する
- commit / push / PR 作成 / CI / merge はこのパイプラインでは実行しない
- 二重実行・同時実行・承認後の指紋変更・期限切れトークンを拒否する
- `--resume` は fix 状態・承認状態・遷移履歴を変更しない
- 失敗・拒否時も main は変更しない
