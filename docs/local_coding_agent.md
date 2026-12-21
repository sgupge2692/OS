# Local Coding Agent（MVP）

最終更新: 2026-12-17

## 1. 目的

自然言語のタスクから、ローカル LLM（Ollama）と安全な Tool を使って
ワークスペース内のコードを生成・編集し、テスト実行と修正を繰り返す。

- RyotaOS 本体のリポジトリは書き換えない。
- 生成物は `data/workspace/<name>/` に隔離する。
- commit / push / PR / merge は自動実行しない。

## 2. 構成

| 要素 | 役割 |
|---|---|
| `agents/local_coding_agent.py` | 計画・Tool 呼び出し・テスト・修正ループ |
| `core/tools.py` | Tool Registry、ワークスペース制限、権限、timeout、実行ログ |
| `core/llm.py` | Ollama Provider（Tool Calling、JSON、timeout） |
| `ryotaos/coding_cli.py` | `code agent` コマンド |

## 3. ループ

1. システムプロンプトとタスクを渡す。
2. モデルが Tool 呼び出し JSON、または native `tool_calls` を返す。
   Ollama のモデル capability に `tools` がない場合は native tools を送らず、
   JSON mode の Tool 呼び出し形式へ自動で切り替える（capability 不明時は従来どおり）。
3. Tool Registry が引数スキーマ・権限・パスを検証して実行する。
4. 結果をモデルに返す。
5. ファイル変更後はテストを実行する。
6. テスト失敗なら出力を渡して修正させる（最大 3 回）。
7. `{"final": {...}}` で完了。テスト未実行なら自動実行する。

同一 Tool・同一引数は重複実行しない。読み取り Tool はファイル変更後に
再実行できる。書き込み Tool は常に重複を拒否する。ローカル LLM には
相対パス、`run_tests` の許可形式、`edit_file` の一意な `old`、テスト成功後の
即 `final`、エラー時の引数修正をプロンプトと Tool エラー案内で明示する。

## 4. Tool

| Tool | 権限 | 内容 |
|---|---|---|
| `list_skills` | read | Skill 仕様一覧 |
| `read_file` | read | UTF-8 テキストを読む |
| `write_file` | write | ファイル作成・上書き |
| `edit_file` | write | 一意な文字列を置換 |
| `list_files` | read | ファイル一覧 |
| `run_tests` | execute | pytest / npm test / docker compose config のみ |
| `inspect_project` | read | 構成・テストコマンドの検出 |
| `git_status` | read | `git status --porcelain` |
| `git_diff` | read | `git diff` |

`run_tests` の許可形式:

- `python -m pytest ...`
- `python3 -m pytest ...`
- `pytest ...`
- `npm test ...`
- `npm run test ...`
- `npx vitest run ...`
- `docker compose config ...`

上記以外のコマンド、シェルメタ文字を含む任意コマンドは拒否する。

## 5. 安全制約

- パスは `data/workspace/<name>/` 配下に解決できるものだけ許可する。
- 絶対パス、`..`、シンボリックリンクによる外部参照を拒否する。
- `.git`、`.venv`、`node_modules`、`__pycache__` は Tool から保護する。
- `.env`、秘密鍵、`credentials.json`、`.pem`、`.key` は拒否する。
- 読み書きは UTF-8 テキストのみ。バイナリと 256KB 超は拒否する。
- Tool 実行は `data/logs/tool_executions.jsonl` に記録する。内容は保存しない。
- 実装前後の公開関数・クラス・メソッドを AST で比較し、既存テストはハッシュで保護する。
  既存テストの無断変更や、リファクタ時の公開 API 破壊は承認要求を記録して未完了にする。
  詳細は `docs/api_contract.md`。
- 未登録 Tool・不正引数は `error_code` 付きで拒否し、許可 Tool と JSON Schema を
  示して最大 3 回まで安全に再生成する。詳細は `docs/tool_calling_safety.md`。
- テスト失敗時は失敗テスト名・エラー箇所・関連コードを解析し、`fix_history` と
  同じ修正の再実行防止、再テスト・回帰確認を行う。詳細は `docs/auto_fix_improvement.md`。
- Agent 実行は `data/logs/coding_agent.jsonl` に記録する。
- LLM は loopback の Ollama のみ。有料 API へフォールバックしない。

## 6. CLI

```bash
python -m ryotaos code agent \
  --task "FizzBuzz の関数と pytest テストを作り、テストを通して" \
  --workspace fizzbuzz \
  --model qwen2.5-coder:14b \
  --max-steps 16 \
  --max-fixes 3 \
  --timeout 300
```

| オプション | 既定 |
|---|---|
| `--workspace` | タスクから生成した slug |
| `--model` | `RYOTAOS_OLLAMA_MODEL` / 設定値 |
| `--max-steps` | 16 |
| `--max-fixes` | 3 |
| `--timeout` | 300 秒 |
| `--json` | 結果を JSON で出力 |

終了コードは `completed` のとき 0、それ以外は 2。

## 7. 要件定義・レビュー・PR 提案・モデル比較

### 要件定義

自然言語タスクを決定論的に構造化し、目的・タスク・受け入れ条件・制約・
対象外・リスク・推定テストコマンドを出力する。LLM は使わない。

```bash
python3 -m ryotaos code requirements --task "FizzBuzz の CLI と pytest テストを作る"
python3 -m ryotaos code requirements --task-file task.md --workspace fizzbuzz --write
```

`--write` はワークスペース内に `REQUIREMENTS.md` を書き出す。既存ファイルは
`--force` なしで上書きしない。

### Multi-Agent Review 連携

`code agent --review` は完了後にワークスペース内の変更ファイルからレビュー用
スナップショット差分を生成し、既存の Multi-Agent Review に渡す。差分は現在内容を
追加行として表現するため、厳密な変更前後 diff ではない。テスト根拠はテスト
コマンド単位の passed / failed / error 件数。

- 危険パターン・認証・秘密情報らしき変更は Security / DevOps を追加して判定する
- レビューは読み取り専用で、ファイル・DB・ログを変更しない

### PR 提案

`code pr-plan` は `data/logs/coding_agent.jsonl` の最新結果から PR タイトル・本文・
ブランチ名・実行予定コマンドを生成する。**git / gh は実行しない**。
`executed: false`、`requires_user_approval: true` を常に返す。

```bash
python3 -m ryotaos code pr-plan --workspace fizzbuzz --review
```

### モデル比較

複数の Ollama モデルで同じタスクを別ワークスペースに実行し、完了状態・テスト結果・
修正回数・重複呼び出し・Tool 成功率・実行時間を比較する。

```bash
python3 -m ryotaos code evaluate \
  --task "hello.py に greet を作り pytest テストを書く" \
  --model gemma2:2b --model qwen2.5-coder:14b
```

スコアは完了 40 / テスト成功 30 / ファイル変更 10 / 信頼性 20（修正・重複で減点）の
目安で、絶対的な品質指標ではない。有料 API は使わない。詳細は
`docs/model_evaluation.md`。

## 8. 制限

- 生成品質はローカルモデル依存。14B でも長いファイルは時間がかかる。
- Web アプリ全体の生成は本 Agent だけでは難しいため、テンプレートと
  役割分担を持つ Web App Generator を別途用意する。
- GUI からの実行、会議連携は未実装。Multi-Agent Review は CLI の `--review` で連携済み。
- commit / push / PR / merge は行わない。既存の `code plan/apply` と
  承認フローを経由する。

## 9. 実機確認（2026-12-16）

`qwen2.5-coder:14b` / MacBook M4 24GB で実行。

```bash
python -m ryotaos code agent \
  --task "hello.py に greet(name) 関数を作り、pytest テストを書いて通す" \
  --workspace agent-smoke --model qwen2.5-coder:14b --max-steps 8 --max-fixes 2
```

- 結果: `completed`、7 ステップ、修正 0 回、約 98 秒
- 生成: `hello.py`, `test_hello.py`
- テスト: `pytest` 1 passed
- モデルが最初に絶対パスを指定したが、Tool 側で拒否し、その後 `.` で再実行した
- テスト実行時に `__pycache__` を削除し、同サイズ編集でも古い bytecode を使わない

## 10. テスト

```bash
python -m pytest tests/test_tools.py tests/test_local_coding_agent.py tests/test_coding_workflow.py
```

- パストラバーサル・シンボリックリンク・秘密情報の拒否
- 書き込み権限・サイズ制限
- テストコマンドの許可制御
- 生成→テスト失敗→修正→成功
- 重複 Tool 呼び出しの抑止
- 最大ステップ・最大修正回数・LLM エラー
- 要件抽出・要件ファイル上書き防止
- Multi-Agent Review 連携・危険変更の承認要求
- PR 提案が未実行・承認必須であること
- モデル比較の指標と順位付け

## 11. 実行品質改善（2026-12-20）

- Phase 1 Tool Protocol: `final` は Tool ではなく終了応答として正規化する。
  Tool Registry の登録名だけを実行可能とし、同一の未登録 Tool 呼び出しは再実行しない。
- Phase 2 Completion Verification: `final` 時にワークスペース差分・必須ファイル・
  テスト成功・公開受け入れ条件を独立検証し、未達なら完了を拒否して不足条件を返す。
- Phase 3 Contract Preservation: 公開関数/クラス/メソッドの引数・戻り値に加え、
  送出する例外型も AST で比較し、既存テストの変更・削除を拒否する。
- Phase 4 Step Budget: 残りステップ、進捗チェックポイント、再計画イベント、
  履歴の進捗要約を記録し、上限を超える呼び出しを防ぐ。
- 詳細は `docs/execution_quality.md`。Benchmark には `--suite unseen` の未見 holdout 課題がある。
