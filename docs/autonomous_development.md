# Autonomous Development Loop（安全な自律開発ループ）

最終更新: 2026-12-19
Issue: #192

## 1. 目的

Issue / タスクから、ブランチ作成、設計レビュー、実装、テスト、コードレビュー、
PR 提案、CI、条件付き Squash Merge までを一連で実行する。安全な操作は自動化し、
commit / push / PR 作成 / merge などの高リスク操作は Approval Center と
ユーザー承認（再認証 + 確認フレーズ + ワンタイムトークン）を必須にする。

```
Issue / Task
  → 要件分析
  → 新規 worktree + feature ブランチ
  → Multi-Agent 設計レビュー
  → Local Coding Agent 実装
  → テスト
  → コードレビュー
  → PR 提案
  → high リスク承認依頼（ここで停止）
  → ユーザー承認
  → commit → push → PR → CI → 条件付き merge
```

## 2. 実行

```bash
python3 -m ryotaos code auto \
  --task "FizzBuzz の関数と pytest テストを作り、テストを通して" \
  --workspace auto-fizzbuzz \
  --model qwen2.5-coder:14b

python3 -m ryotaos code auto --issue 192 --repo . --base main

python3 -m ryotaos code auto-approve \
  --operation-id <operation_id> \
  --confirm-phrase <confirm_phrase> \
  --reauth
```

| コマンド / オプション | 内容 |
|---|---|
| `code auto --task` | タスク内容 |
| `--task-file` | タスク内容のファイル |
| `--issue` | GitHub Issue 番号（`gh issue view` で読み取りのみ） |
| `--repo` / `--base` | 対象リポジトリと base ブランチ |
| `--branch` | 作業ブランチ名（未指定ならタスクから自動生成） |
| `--workspace` | worktree 名とレポート ID の接頭辞 |
| `--model` | Ollama モデル（既定: 設定値） |
| `--max-steps` / `--max-fixes` / `--timeout` | Agent の実行制限 |
| `--test` | テストコマンド（未指定なら既存プロジェクトから検出） |
| `--json` | レポート全体を JSON 出力 |
| `code auto-approve --operation-id` | 承認対象の操作 ID |
| `--confirm-phrase` | 承認依頼に表示された確認フレーズ |
| `--reauth` | 再認証済みとして承認する |
| `--approve-only` | 承認のみ行い、配信を実行しない |

`code auto` は高リスク承認依頼を作成した時点で `awaiting_approval` を返す。
`auto-approve` は承認後に commit / push / PR / CI / 条件付き merge を実行する。

## 3. 安全境界

- 既存プロジェクトを直接変更せず、`data/worktrees/<prefix>` の新規 worktree と
  新規ブランチだけを使う。既存ブランチ・既存 worktree・存在しない base は拒否する。
- 実装は隔離 worktree 内の Local Coding Agent のみが行う。RyotaOS 本体や既存 DB は変更しない。
- commit / push / PR 作成 / CI 待機 / merge は `dev.autonomous.deliver` として
  `HIGH_RISK_OPERATIONS` に登録し、通常の `WRITE_OPERATIONS` とは分離する。
- 承認には再認証、確認フレーズ、操作の payload hash、ワンタイム承認トークンが必要。
  トークンは実行時に原子的に消費し、二重実行を拒否する。
- merge はテスト成功、設計レビュー承認、コードレビュー承認、PR 提案成功、
  `merge_allowed=true`、CI 成功がすべて揃った場合のみ実行する。
- 設計レビューまたはコードレビューがユーザー承認を要求した場合は、実装・配信へ進まず停止する。
- 有料 API・クラウド LLM へフォールバックせず、ローカル Ollama のみを使う。
- 既存データ・秘密情報・外部公開設定を変更しない。

## 4. 状態と成果物

| 状態 | 意味 |
|---|---|
| `awaiting_approval` | 安全な工程が完了し、high リスク承認待ち |
| `blocked` | テスト失敗・レビュー要修正・CI 失敗などで停止 |
| `needs_approval` | 設計レビューがユーザー承認を要求して停止 |
| `completed` | 承認依頼を行わない設定で安全な工程のみ完了 |

- レポート: `data/autonomous_dev/<report_id>-report.json`
- 実行ログ: `data/logs/autonomous_development.jsonl`
- 承認操作: `data/gui_operations.db`（`dev.autonomous.deliver`, risk `high`）
- Agent ログ: `data/logs/coding_agent.jsonl`

レポートとログには、タスク、ブランチ、base、worktree、モデル、設計レビュー、
実装結果、テスト、コードレビュー、指摘、Security 指摘、merge 判定理由、
再試行回数、工程別時間、トークン使用量、承認 ID・状態を保存する。

## 5. 承認と配信

1. `code auto` が `dev.autonomous.deliver` のプレビューを作成する。
2. ユーザーは Approval Center / Control Center で対象・リスク・確認フレーズを確認する。
3. `code auto-approve --reauth` で承認し、ワンタイムトークンを取得する。
4. `SubprocessDeliveryAdapter` が commit → push → PR → CI を実行する。
5. CI が成功し、`merge_allowed=true` の場合のみ Squash Merge する。
   CI 失敗・タイムアウト・merge 不許可の場合は merge しない。

`--approve-only` は承認だけを行い、配信は別操作として扱う。

## 6. Control Center

`/control` は自律開発ログを読み取り専用で集約し、以下を表示する。

- 実行中・承認待ちのタスク
- タスクごとの状態・工程・ブランチ・テスト結果
- 設計レビューとコードレビューの判定・承認要否
- 意見の相違、レビュー指摘、Security 指摘
- merge 許可、承認 ID・状態
- 修正回数・重複呼び出し・工程別時間・トークン使用量

高リスク承認は既存の「承認待ち操作」に `risk=high` として表示する。
Control Center は表示のみで、承認・実行は行わない。

## 7. 制約

- `code auto` の設計・コードレビューは決定論的ルールであり、LLM レビューではない。
- ローカル Ollama のみを対象とし、有料 API へフォールバックしない。
- CI 待機は `gh pr view` のポーリングで、タイムアウト時は merge しない。
- Docker daemon が利用できない環境では、Docker を含む検証は実行できない。
- 本番運用では、承認者が内容と diff を確認してから `auto-approve` を実行する。
- 単体テストは偽 Agent / 偽 Adapter を使い、実リポジトリへの push / merge は行わない。

## 8. テスト

`tests/test_autonomous_development.py` で以下を確認する。

- 安全な工程の実行、worktree 分離、レポート・ログ・承認依頼の作成
- 確認フレーズ・再認証・ワンタイムトークンなしでは配信できないこと
- 承認後の commit / push / PR / CI / merge の順序
- CI 失敗時に merge しないこと
- レビュー要修正・テスト失敗・設計承認要求・既存ブランチで停止すること
- CLI `code auto --json` と `code auto-approve` の承認・実行
