# Dynamic Team Selection

タスク種別・難易度・リスクを決定論的に判定し、Multi-Agent Company の8役職から実行するチームを選択して理由を記録する仕組み。

## 判定

- **タスク種別**: `webapp` / `security` / `devops` / `api` / `database` / `frontend` / `test` / `refactor` / `docs` / `bug_fix` / `general`
- **難易度**: タスク種別の基礎点、複雑さキーワード、タスク長、対象ファイル数、テスト失敗有無から `low` / `medium` / `high`
- **リスク**: 認証・秘密情報・削除・外部公開・任意コマンド・本番・移行などの高リスク語、bypass 要求、機密ファイルパス、タスク種別・変更語から `low` / `medium` / `high`
- 高リスク時は `requires_user_approval=true` とし、承認ゲートを追加する方向にのみ判定する

## 役職選択

- 全タスクで必須: `software_engineer` / `qa_engineer`
- `product_manager`: 小規模修正（低難易度・低リスクの bug_fix/test/docs）とセキュリティ専門タスク以外で追加
- 追加候補: `cto`（設計・中〜高難易度）、`security_engineer`（高リスク・認証・秘密情報・外部公開）、`ui_ux_designer`（UI・フロントエンド）、`devops_engineer`（CI・Docker・デプロイ・database/security・高難易度）、`ceo`（高難易度・Web アプリ）
- 例: 小規模修正は `software_engineer` + `qa_engineer`、通常開発は `product_manager` + `cto` + `software_engineer` + `qa_engineer`、認証・DB・セキュリティは `cto` + `security_engineer` + `software_engineer` + `qa_engineer` + `devops_engineer`
- 既存の Role Registry の役職のみを選び、未登録役職・安全ルールを上書きできる役職は拒否する
- `selected_roles` に各役職の選択理由、`excluded_roles` に除外理由を記録する
- `verification.independent_verification=false` を明示し、決定論的ルールの一致を独立検証として扱わない
- `safety.safety_rules_relaxed=false` / `can_override_safety=false` を常に記録する

## 連携

- `build_design_review` の結果と `coding_context` に `team_selection` を含める（既存の8役職設計意見は互換性のため維持）
- `code auto` のレポート要約に `team_type` / `team_difficulty` / `team_risk` / `team_selected_roles` / `team_size` を記録する
- `code design --llm --team` は選択された役職だけを LLM レビュー対象にする（`--max-roles` の上限は維持）
- `code team --task ...` で選択結果を単体確認できる

## CLI

```bash
python3 -m ryotaos code team --task "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って"
python3 -m ryotaos code team --task "認証機能を追加する" --files "src/auth.py,.env" --json
python3 -m ryotaos code design --task "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って" --llm --team
```

## 制約

- LLM・有料 API・外部送信・DB 書き込みは行わない
- 判定はキーワードベースの決定論的ルールであり、内容の意味理解や独立検証ではない
- 高リスク判定は安全ルールを緩和せず、承認・追加レビューを増やす方向にのみ使う
