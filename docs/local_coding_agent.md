# Local Coding Agent（MVP）

最終更新: 2026-12-16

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
3. Tool Registry が引数スキーマ・権限・パスを検証して実行する。
4. 結果をモデルに返す。
5. ファイル変更後はテストを実行する。
6. テスト失敗なら出力を渡して修正させる（最大 3 回）。
7. `{"final": {...}}` で完了。テスト未実行なら自動実行する。

同一 Tool・同一引数は重複実行しない。読み取り Tool はファイル変更後に
再実行できる。書き込み Tool は常に重複を拒否する。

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

## 7. 制限

- 生成品質はローカルモデル依存。14B でも長いファイルは時間がかかる。
- Web アプリ全体の生成は本 Agent だけでは難しいため、テンプレートと
  役割分担を持つ Web App Generator を別途用意する。
- GUI からの実行、Multi-Agent のレビュー・会議連携は未実装。
- commit / push / PR / merge は行わない。既存の `code plan/apply` と
  承認フローを経由する。

## 8. 実機確認（2026-12-16）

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

## 9. テスト

```bash
python -m pytest tests/test_tools.py tests/test_local_coding_agent.py
```

- パストラバーサル・シンボリックリンク・秘密情報の拒否
- 書き込み権限・サイズ制限
- テストコマンドの許可制御
- 生成→テスト失敗→修正→成功
- 重複 Tool 呼び出しの抑止
- 最大ステップ・最大修正回数・LLM エラー
