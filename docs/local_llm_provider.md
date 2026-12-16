# Local LLM Provider（Ollama）

最終更新: 2026-12-16

## 1. 方針

- Ollama を優先し、stdlib のみで接続する。
- 有料 API・クラウド LLM への自動フォールバックは行わない。
- 既定では loopback（127.0.0.1 / localhost / ::1）の Ollama のみ許可する。
- モデルの自動ダウンロードは行わない。
- 推論結果は呼び出し側でスキーマ検証する。

## 2. 設定

`config/settings.json` または環境変数で指定する。

```json
{
  "llm": {
    "enabled": true,
    "base_url": "http://127.0.0.1:11434",
    "model": "qwen2.5-coder:14b",
    "timeout_sec": 120,
    "max_tokens": 2048
  }
}
```

| 環境変数 | 内容 |
|---|---|
| `RYOTAOS_LLM_ENABLED` | LLM の有効化 |
| `RYOTAOS_OLLAMA_URL` | Ollama の URL |
| `RYOTAOS_OLLAMA_MODEL` | 既定モデル |
| `RYOTAOS_LLM_TIMEOUT_SEC` | タイムアウト秒 |
| `RYOTAOS_LLM_MAX_TOKENS` | 最大生成トークン |

## 3. 機能

| 機能 | 実装 |
|---|---|
| 接続確認 | `GET /api/version` と `/api/tags` |
| モデル一覧 | `GET /api/tags` |
| モデル詳細・ライセンス | `POST /api/show` |
| モデル選択・切替 | `--model`、設定値、環境変数 |
| 推論 | `POST /api/chat`（stream=false） |
| Tool Calling | `tools` を渡し、`message.tool_calls` を正規化 |
| JSON 構造化出力 | `format=json` と JSON パース |
| タイムアウト | 接続・応答の両方 |
| エラー処理 | 接続失敗・HTTP エラー・不正 JSON を例外化 |
| 推論時間 | wall / total / load / eval 時間 |
| モデル別比較 | `llm bench` |
| メモリ使用量 | `/api/ps` と OS メモリ情報 |

## 4. CLI

```bash
python -m ryotaos llm status
python -m ryotaos llm models
python -m ryotaos llm show qwen2.5-coder:14b
python -m ryotaos llm chat "PythonでFizzBuzzを書いて" --model qwen2.5-coder:14b
python -m ryotaos llm chat '{"ok": true}' --model qwen2.5-coder:14b --json-mode
python -m ryotaos llm bench --model gemma2:2b --model qwen2.5-coder:14b
```

## 5. エラー時の挙動

- Ollama 未起動: `LLMConnectionError` を返し、処理を継続しない。
- タイムアウト: `LLMTimeoutError`。自動再試行は行わない。
- HTTP エラー・不正 JSON: `LLMResponseError`。
- LLM 無効化: `LLMDisabledError`。

有料 API へのフォールバックは実装しない。

## 6. 将来拡張

Provider Interface（`LLMProvider`）を維持し、Phase 6 で複数モデル・リモート GPU を追加する。
リモート接続は `allow_remote=True` の明示指定とユーザー承認を必須にする。
