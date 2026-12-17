# Coding Agent E2E

最終更新: 2026-12-17
Issue: #158

## 目的

「TODO管理Webアプリを作って」のような自然言語から、要件定義、コード生成、
テスト、Local Coding Agent による確認・修正、ローカル起動までを一貫して検証する。
既存の Web App Generator と Local Coding Agent を再利用し、専用ワークスペースだけを使う。

## 実行

```bash
python3 -m ryotaos code e2e \
  --task "TODO管理Webアプリを作って" \
  --workspace coding-e2e-todo \
  --model qwen2.5-coder:14b
python3 -m ryotaos code e2e --task "TODO管理Webアプリを作って" --workspace e2e-2 --json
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
| `--timeout` | LLM 応答タイムアウト秒 |
| `--json` | JSON 出力 |

## ステージ

1. **要件定義**: `core/coding_requirements.py` で目的・タスク・受け入れ条件・制約・リスクを抽出
2. **生成**: `services/web_app_generator.py` で FastAPI + SQLite + React/Vite + Compose の TODO アプリを生成
3. **Local Coding Agent**: backend で pytest を実行し、失敗時は最大2回修正。`python_executable` で専用 venv を使う
4. **テスト**: backend pytest、frontend Vitest
5. **ローカル起動**: `127.0.0.1` の空きポートで uvicorn を起動し、`/healthz`、作成・一覧・更新・削除を smoke test
6. **結果**: 各チェックと安全性メタデータを JSON / テキストで出力

終了コードは全チェック成功で 0、失敗で 2。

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
