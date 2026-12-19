# Coding Agent E2E

最終更新: 2026-12-19
Issue: #158

## 目的

「TODO管理Webアプリを作って」や「React + FastAPI + SQLiteで筋トレ管理Webアプリを作って」
のような自然言語から、要件定義、Multi-Agent 設計レビュー、コード生成、テスト、
Local Coding Agent による確認・修正、ローカル起動、Docker Compose 検証、レビュー保存までを
一貫して検証する。既存の Web App Generator と Local Coding Agent を再利用し、
専用ワークスペースだけを使う。

## 実行

```bash
python3 -m ryotaos code e2e \
  --task "TODO管理Webアプリを作って" \
  --workspace coding-e2e-todo \
  --model qwen2.5-coder:14b
python3 -m ryotaos code e2e --task "TODO管理Webアプリを作って" --workspace e2e-2 --json
python3 -m ryotaos code e2e \
  --task "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って" \
  --workspace fitness-e2e-live \
  --skip-docker --json
```

| オプション | 内容 |
|---|---|
| `--task` / `--task-file` | 自然言語タスク（既定: `TODO管理Webアプリを作って`） |
| `--workspace` | 新規ワークスペース名。既存の非空ワークスペースは拒否 |
| `--model` | Local Coding Agent の Ollama モデル |
| `--skip-install` | venv / npm install を省略 |
| `--skip-frontend` | frontend テストを省略 |
| `--skip-agent` | Local Coding Agent を省略 |
| `--skip-local` | ローカル起動 smoke test を省略 |
| `--skip-docker` | 筋トレ管理 E2E の Docker Compose 検証を省略 |
| `--timeout` | LLM 応答タイムアウト秒 |
| `--json` | JSON 出力 |

## ステージ

1. **要件定義**: `core/coding_requirements.py` で目的・タスク・受け入れ条件・制約・リスクを抽出
2. **生成**: `services/web_app_generator.py` で FastAPI + SQLite + React/Vite + Compose の TODO アプリを生成
3. **Local Coding Agent**: backend で pytest を実行し、失敗時は最大3回修正。`python_executable` で専用 venv を使う
4. **テスト**: backend pytest、frontend Vitest
5. **ローカル起動**: `127.0.0.1` の空きポートで uvicorn を起動し、`/healthz`、作成・一覧・更新・削除を smoke test
6. **結果**: 各チェックと安全性メタデータを JSON / テキストで出力

終了コードは全チェック成功で 0、失敗で 2。

### 筋トレ管理アプリ E2E の追加ステージ

タスクから `fitness` を検出すると `run_fitness_webapp_e2e` を使い、以下を追加検証する。

1. **設計レビュー**: 8 役職の決定論的設計レビュー（CTO / PM / Security / Engineer / QA / DevOps / CEO など）を生成
2. **Engineer 実装**: Web App Generator の筋トレ管理テンプレートを専用ワークスペースに生成し、任意で Local Coding Agent を実行
3. **QA**: backend pytest、frontend Vitest、React build、loopback で FastAPI を起動した SQLite CRUD smoke
4. **DevOps**: `docker compose up --build -d` で backend/frontend を起動し、`/healthz` と frontend タイトルを確認後 `down -v`（Docker daemon がない環境では `--skip-docker`）
5. **レビュー保存**: 設計レビュー・コードレビュー・PM/CTO/Security/Engineer/QA/DevOps/CEO の各ステージ結果を
   `<workspace>/reviews/multi_agent_workflow.json` へ保存

## 実機確認（2026-12-19 筋トレ管理 E2E）

`data/workspace/fitness-e2e-live` で `qwen2.5-coder:14b` と `--skip-docker` を指定して実行。

- 要件定義・生成・設計レビュー: OK（`approve_with_comments`、8 役職）
- Local Coding Agent: completed（2 steps / fixes 0）
- backend pytest: 3 passed
- frontend Vitest: 2 passed
- React build: 成功
- local loopback 起動 + SQLite CRUD（healthz / create / list / update / delete）: OK
- Docker Compose: この実行環境では daemon が利用できず skipped。`docker compose config -q` は成功
- レビュー保存: `reviews/multi_agent_workflow.json`、全ステージ `ok`（Security は `reviewed`）

## 安全制約

- 生成先は `data/workspace/<name>/` のみ。既存の非空ワークスペースは上書きしない
- 既存プロジェクト・RyotaOS 本体・既存 DB は変更しない
- commit / push / PR / merge は行わない
- ローカル起動は `127.0.0.1` のみ。外部公開しない
- 有料 API は使わず、Ollama はローカル接続のみ
- 秘密情報・`.env` は生成しない

## 実機確認（2026-12-17）

`qwen2.5-coder:14b` / MacBook M4 24GB で実行し、`completed` を確認。

- 要件定義・生成: OK
- Local Coding Agent: completed（2 steps / fixes 0）
- backend pytest / frontend Vitest: OK
- local loopback 起動 + CRUD smoke: OK

## テスト

`tests/test_coding_e2e.py` で専用ワークスペース、既存ワークスペース拒否、
エージェント/テスト失敗時の記録、`python_executable` の適用、CLI JSON を確認する。


## 自動修正レポートと画面構成（2026-12-19）

- `code e2e` のレポートに `auto_fix` を追加し、Coding Agent による自動修正の有効/無効、最大修正回数（3）、status、fixes、失敗検出、エラー取得、修正適用、再テスト回数、修正成功/未修正件数、重複Tool呼び出し防止数、`workspace_only=true`、`safety_rules_relaxed=false` を記録する。
- Web App Generator の `generated.screen_plan` に、仕様から生成したページ構成・検出要件・生成機能を記録する。
