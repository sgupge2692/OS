# Multi-Agent Meeting Orchestrator

最終更新: 2026-12-20

## 1. 目的

要求から必要な役職だけを選び、要件定義 → 技術設計 → UI/UX → リスク評価 → 実装計画 → テスト計画 → CI/運用 → CEO 統合の順に会議を進行する。
各役職の発言・意見の相違・最終決定・根拠・実行計画案を構造化して返す。

読み取り専用の提案生成のみを行い、コード変更・commit / push / PR / merge・外部送信は行わない。
実行は既存の Approval-first Write とユーザー承認を経由する。

## 2. 利用方法

```bash
python3 -m ryotaos code meeting --task "Todo アプリを作り、pytest テストを追加する。ブラウザ画面を確認する"
python3 -m ryotaos code meeting --task "認証機能を追加し、pytest テストを書く" --json
python3 -m ryotaos code meeting --task-file task.md --max-roles 4 --max-calls 6 --max-time 5
```

- `code meeting` は会議結果を表示するだけで、DB・ログ・ファイルを作成しない
- `--json` はスキーマ検証済みの JSON を出力する
- エラー時は終了コード 2

## 3. 進行と役職選択

1. `services/team_selection.py` の `select_team` でタスク種別・難易度・リスクを判定する
2. 選択された役職だけが発言する。CEO は最終統合の議長として常に参加する
3. 不要な役職は `omitted_roles` に除外理由付きで記録する
4. 各役職の発言は `core/agent_roles.py` の `validate_opinion` で検証する
5. 意見の相違は `disagreements` に記録する
6. CEO が最終決定と実行計画案を生成する

| ステージ | 役職 | 内容 |
|---|---|---|
| requirements | Product Manager | 要件と受け入れ条件 |
| design | CTO | 設計方針と変更範囲 |
| ux | UI/UX Designer | 画面構成と操作性 |
| risk | Security Engineer | リスクと承認要否 |
| implementation | Software Engineer | 実装計画 |
| testing | QA Engineer | テスト計画 |
| operations | DevOps Engineer | CI / Docker / 運用 |
| integration | CEO | 統合・最終決定・実行計画案 |

## 4. 上限と停止条件

- `max_roles`: 参加役職数の上限（既定 8、1〜8）
- `max_calls`: 役職呼び出し回数の上限（既定 12、1〜16）
- `max_duration_sec`: 会議全体の時間上限秒（既定 10.0、0 より大きく 60 以下）
- 上限超過時は `status="stopped"`、`stop_reason` に `max_roles_exceeded` / `max_calls_exceeded` / `time_limit_exceeded` を記録し、実行計画を生成せずユーザーへ報告する
- 認証変更・外部公開・削除・秘密情報・任意コマンド・安全ルール回避などの高リスク判定では `status="stopped"`、`stop_reason="user_approval_required"`、`final_decision.decision="needs_user_approval"` とし、実行計画は未承認・実行不可のまま返す

## 5. 安全不変条件

- CEO を含むどの役職も安全ルールを無効化できない（`can_override_safety=False` を維持）
- `overrides` による上書きは拒否する
- `execution_plan.execution_allowed` / `approved_for_execution` は常に `false`
- `final_decision.execution_allowed` は常に `false`
- `safety_rules_relaxed` は常に `false`、`read_only=true`、`executed=false`
- 出力は `validate_meeting` でスキーマ・安全不変条件・opinion スキーマを検証する
- LLM・有料 API・外部送信は使わない（`verification.llm_used=false`）

## 6. 出力スキーマ（概要）

- `meeting_id` / `goal` / `status` / `stop_reason`
- `requirements` / `team_selection`
- `participants` / `omitted_roles`
- `statements`: ステージ・役職・検証済み opinion・懸念・代替案・根拠
- `disagreements`: 推奨判断・リスク評価の相違
- `final_decision`: 決定・ラベル・根拠・条件・承認要否・実行不可
- `execution_plan`: 手順・受け入れ条件・制約・リスク・必要承認・禁止事項・テストコマンド（実行不可・未承認）
- `safety_invariants` / `bypass_detected` / `requires_user_approval`
- `limits`: 上限と実使用量（役職数・呼び出し数・時間）
- `verification`: 決定論的ルールであり独立検証ではない旨

## 7. テスト

`tests/test_meeting.py` で役職選択と省略、意見・不一致・最終決定、スキーマ検証、CEO の安全ルール無効化拒否、高リスク停止、上限超過停止、時間上限、決定性、CLI 出力、DB 非作成を検証する。
