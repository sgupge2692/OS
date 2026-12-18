# Multi-Agent Review（Phase 2）

最終更新: 2026-12-17

## 1. 目的

既存の Agent Role Registry（8 役職）を再利用し、コード差分と実際の
テスト結果から役職ごとのレビューを決定論的に生成する。

- 通常の変更: Product Manager / CTO / Software Engineer / QA Engineer
- 重要な変更: 上記に Security Engineer / DevOps Engineer を追加
- 実際の diff とテストログを根拠にする。テスト結果が未提供の場合は承認しない
- LLM・外部 API・DB 書き込みは行わない

## 2. 重要変更の判定

次のいずれかに該当すると Security / DevOps が参加する。`--important` で明示指定もできる。

- 認証・認可・秘密情報・`.env`・credential・token 関連のパス
- `.github/`・Dockerfile・Compose・依存関係・設定・マイグレーション
- ファイル削除
- 危険パターン: `shell=True`, `os.system`, `eval`, `exec`, `pickle.loads`,
  `chmod 777`, `rm -rf`, `0.0.0.0`, CORS ワイルドカード, 秘密情報らしき代入

## 3. 出力

各役職は以下を返す。

| 項目 | 内容 |
|---|---|
| `evaluation` | 評価（承認 / 条件付き承認 / 要修正 / 要承認） |
| `rationale` | 根拠（差分概要・テスト結果） |
| `concerns` | 懸念 |
| `alternatives` | 代替案 |
| `recommendation` | 推奨判断（`approve` / `approve_with_comments` / `request_changes` / `needs_user_approval`） |

互換性のため、各役職の出力には Phase 1 の `OPINION_SCHEMA` に適合する
`opinion` も含める（`validate_opinion` で検証済み）。

全体の `decision` は次の順で決まる。

1. いずれかが `requires_user_approval=True` → `needs_user_approval`
2. いずれかが `request_changes` → `request_changes`
3. いずれかが `approve_with_comments` → `approve_with_comments`
4. それ以外 → `approve`

## 4. CLI

```bash
git diff main...HEAD > /tmp/change.diff
pytest -q > /tmp/tests.log 2>&1
python -m ryotaos review --diff /tmp/change.diff --test-log /tmp/tests.log
python -m ryotaos review --diff /tmp/change.diff --test-log /tmp/tests.log --json
```

| オプション | 内容 |
|---|---|
| `--diff` | unified diff ファイル（`-` で標準入力） |
| `--test-log` | pytest / vitest 等の実行ログ |
| `--tests-passed` / `--tests-failed` / `--tests-errors` | ログより優先する件数指定 |
| `--important` | Security / DevOps を必須参加にする |
| `--json` | JSON 出力 |

終了コードは成功時 0、入力エラー時 2。判定が `request_changes` でも
CLI 自体は 0 を返す（判定は出力で確認する）。

## 5. 安全制約

- 読み取り専用。リポジトリ・DB・設定を変更しない。
- 外部通信・有料 API・LLM 呼び出しなし。
- 危険パターンや削除を検出すると Security が `requires_user_approval=True` を返す。
- 役職は既存 Registry の 8 役職のみを使い、CEO を含め安全ルールを上書きできない。

## 6. 制限

- 判定はキーワードと差分構造に基づく決定論的ルールであり、意味理解は行わない。
- テストログの件数は `N passed` / `N failed` / `N errors` 形式を想定する。
- 会議の進行・意見の統合は Phase 3（Meeting Orchestrator、#121）で扱う。
- GUI 表示は Phase 5（#123）で扱う。
- Coding Agent の設計コンテキスト連携（8 役職の設計意見）は Phase 4 として
  `docs/multi_agent_coding.md` に実装済み。`code design` と `code plan --design` /
  `code agent --design` / `code pr-plan --design` で利用できる。

## 7. テスト

```bash
python -m pytest tests/test_multi_agent_review.py
```

- 通常変更で 4 役職、重要変更で 6 役職
- 各役職の 5 項目と `OPINION_SCHEMA` 適合
- テスト失敗・テスト結果未提供時の `request_changes`
- 危険パターン・秘密情報・削除・依存変更の検出
- CLI の JSON / stdin / ファイル欠如
- LLM・ネットワーク import がないこと
