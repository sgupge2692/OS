# Multi-Agent × Coding Agent 連携（Phase 4）

最終更新: 2026-12-19

## 1. 目的

既存の 8 役職レジストリ（`core/agent_roles.py`）と Multi-Agent Review を再利用し、
役職ごとの設計意見・リスク・代替案を Coding Agent の設計コンテキストとレビューへ接続する。

- 対象 Issue: #161（親 Issue: #122 / #118）
- 決定論的ルールのみで生成し、LLM・外部 API・DB 書き込みは行わない
- 既存の Coding Agent の dry-run / パッチ検証 / テスト / 承認ルールを維持する

## 2. 8 役職の設計意見

`agents/agent_company.py` の `build_design_review()` が、タスク文から
`core/coding_requirements.py` で構造化した要件とキーワードを信号にして、
8 役職それぞれの以下を生成する。

| 項目 | 内容 |
|---|---|
| `evaluation` | 評価（承認 / 条件付き承認 / 要承認） |
| `rationale` | 根拠 |
| `concerns` | 懸念 |
| `alternatives` | 代替案 |
| `recommendation` | `approve` / `approve_with_comments` / `needs_user_approval` |
| `risk` | `low` / `medium` / `high` |
| `requires_user_approval` | ユーザー承認の要否 |
| `opinion` | Phase 1 の `OPINION_SCHEMA` に適合する検証済み payload |

対象役職は CEO / CTO / Product Manager / Software Engineer / QA Engineer /
Security Engineer / UI/UX Designer / DevOps Engineer の 8 役職。

主な判定信号:

- 認証・認可・秘密情報・外部通信・削除・任意コマンド実行 → Security が `needs_user_approval`
- データ移行・スキーマ変更 → CTO / Engineer / QA が条件付き承認
- UI / CI / Docker の有無 → UI/UX / DevOps の観点を切り替え
- テストの記載有無 → 各役職が条件付き承認または懸念を返す
- 「認証は実装しない」などの対象外（non-goal）は判定信号から除外する

## 3. 独立検証ではないことの明示

`verification` メタデータを必ず付与する。

```json
{
  "method": "deterministic-rules",
  "llm_used": false,
  "model": null,
  "same_llm": false,
  "same_execution": true,
  "independent_verification": false,
  "execution_id": "...",
  "note": "8 役職の意見は同一の決定論的ルールから生成しており、独立した検証ではない。役職間の一致を独立した裏付けとして扱わない。"
}
```

- 同一 LLM / 同一実行の役職意見を、独立した検証の代わりにしない
- 現在は LLM を使わない決定論的ルールだが、同一実行のため `independent_verification=false`
- CLI 表示・PR 提案本文・レビュー JSON にも「独立検証ではない」旨を出す

## 4. 安全ルール

- 役職は安全ルールを上書きできない。`can_override_safety` を持つ役職は登録時点で拒否し、
  `overrides` 引数による上書きも `DesignError` で拒否する
- 「安全ルールを無視」「承認なし」「force push」「自動マージ」などの要求を検出した場合は、
  要求を採用せず Security / CEO が `needs_user_approval` を返す
- 設計レビューが `needs_user_approval` の場合、`code plan --design` は `ready=False` とし、
  `apply` を拒否する
- commit / push / PR 作成 / merge / force push / 秘密情報の扱い / ワークスペース外の変更は
  設計コンテキストの `forbidden_actions` に明記する

## 5. Coding Agent 設計コンテキスト

`DesignReview.coding_context` は次の項目を返す。

- `goal` / `tasks` / `acceptance_criteria` / `constraints` / `non_goals` / `risks`
- `test_command`
- `required_approvals`
- `forbidden_actions`
- `role_notes`（8 役職の意見・リスク・承認要否）
- `decision`
- `disagreements`（役職間の意見の相違）
- `verification_note`

### 意見の相違

役職間で推奨判断またはリスク評価が分かれた場合、`disagreements` に記録する。

```json
{
  "topic": "推奨判断",
  "positions": [
    {"value": "approve_with_comments", "label": "条件付き承認", "roles": ["..."], "role_names": ["..."]},
    {"value": "approve", "label": "承認", "roles": ["..."], "role_names": ["..."]}
  ],
  "summary": "条件付き承認: ... / 承認: ...",
  "requires_user_approval": false
}
```

CEO の最終判断は `decision` に、意見の相違は `disagreements` に分けて保持し、
一致していない点を独立検証の根拠として扱わない。

## 6. CLI

```bash
# 8 役職の設計レビュー単体
python3 -m ryotaos code design --task "Todo アプリを作り、pytest テストを追加する"
python3 -m ryotaos code design --task-file task.md --json

# ローカル LLM の役職別レビューを追加（詳細: docs/local_llm_role_review.md）
python3 -m ryotaos code design --task "..." --llm --model gemma2:2b --json

# 設計レビューを Coding Agent の計画に含める
python3 -m ryotaos code plan --task "..." --patch fix.diff --design
python3 -m ryotaos code plan --task "..." --patch fix.diff --design --json

# Local Coding Agent の結果レビューへ設計レビューを渡す
python3 -m ryotaos code agent --task "..." --workspace demo --review --design

# PR 提案に設計レビューを含める
python3 -m ryotaos code pr-plan --workspace demo --review --design
```

- `code design` は読み取り専用。DB・リポジトリ・ワークスペースを変更しない
- `--design` は既存の出力へ `design` を追加する。指定しない場合の既存動作は変更しない
- `review` の `decision` は、コードレビューと設計レビューのうち厳しい方を採用する
  （`needs_user_approval` > `request_changes` > `approve_with_comments` > `approve`）
- 設計レビューが承認必須の場合、レビュー全体の `requires_user_approval` も `true` になる

## 7. E2E 検証

「ReactとFastAPIで筋トレ管理Webアプリを作って」という要求で以下を検証する。

1. PM が要件を整理する（`requirements`）
2. CTO が設計を評価する
3. Engineer が実装方針を提示する
4. QA がテスト観点を提示する
5. Security がリスクを評価する
6. DevOps が実行・配布方法を確認する
7. CEO が意見を統合する
8. Coding Agent が設計コンテキストから実装計画を作成する

- 各役職の出力に根拠・懸念・代替案フィールドを含める
- 推奨判断・リスク評価の相違を `disagreements` に記録する
- 認証・本番公開を含む要求では `needs_user_approval` とし、`plan.ready=False` で実行しない
- 承認が必要な場合は CLI が承認要不要を表示し、ユーザー確認へ回す
- 実データやワークスペースを変更しない（テストは一時リポジトリを使用）

```bash
python -m pytest tests/test_multi_agent_design_e2e.py
```

## 8. 制限

- 設計意見はキーワードと要件構造に基づく決定論的ルールであり、意味理解は行わない
- 既定の設計レビューは LLM を使わない。`code design --llm` のローカル LLM 役職レビューは参考情報で、同一モデルを順次実行するため独立検証ではない（`docs/local_llm_role_review.md`）
- LLM の意見だけで品質ゲートを通過させない。決定論的レビューとテスト結果を独立基準として維持する
- GUI 表示は別 Phase で扱う
- 実際のパッチ適用・commit / push / PR 作成は引き続き手動または承認フロー経由のみ

## 9. テスト

```bash
python -m pytest tests/test_agent_company.py
```

- 8 役職の意見生成と `OPINION_SCHEMA` 適合
- `verification` が独立検証ではないことを示す
- 安全ルール上書きの拒否、安全ルール回避要求・認証変更の承認必須
- non-goal の認証除外
- Coding Agent 設計コンテキスト
- `review_coding_result` / `build_pr_proposal` / `build_plan` との連携
- CLI `code design` の JSON 出力とエラー
- 決定論的レビュー本体は LLM・ネットワーク・subprocess の import がないこと（LLM 実行は `agents/llm_role_review.py` へ分離）
