# Web App Generator（MVP）

最終更新: 2026-12-17

## 1. 目的

自然言語の仕様から、ローカルで起動できるフルスタック TODO アプリを
決定論的なテンプレートで生成する。

- LLM は使わず、再現性のある生成物を `data/workspace/<name>/` に出力する。
- RyotaOS 本体のリポジトリは書き換えない。
- 秘密情報・`.env` は生成しない。
- commit / push / PR / merge は自動実行しない。

## 2. 構成

| 要素 | 役割 |
|---|---|
| `services/web_app_generator.py` | 仕様判定・タイトル検証・テンプレート展開 |
| `ryotaos/coding_cli.py code webapp` | ワークスペース解決と CLI 出力 |

MVP で生成できるのは `TODO` / `タスク` / `やること` などのキーワードを含む
TODO アプリのみ。それ以外の仕様は `WebAppError` で拒否する。

## 3. 生成物

| パス | 内容 |
|---|---|
| `README.md` | 起動方法・API・注意 |
| `compose.yaml` | backend / frontend の Docker Compose 定義 |
| `backend/requirements.txt` | FastAPI / uvicorn |
| `backend/requirements-dev.txt` | pytest / httpx |
| `backend/Dockerfile` | backend コンテナ |
| `backend/app/db.py` | SQLite（stdlib `sqlite3`）接続と初期化 |
| `backend/app/schemas.py` | Pydantic スキーマ |
| `backend/app/main.py` | `/api/health` と `/api/todos` CRUD |
| `backend/tests/test_api.py` | FastAPI `TestClient` の CRUD / 検証テスト |
| `frontend/package.json` | React / Vite / TypeScript |
| `frontend/tsconfig.json` | TypeScript 設定 |
| `frontend/vite.config.ts` | `/api` を backend へプロキシ |
| `frontend/index.html` | エントリ HTML |
| `frontend/src/main.tsx` | React ルート |
| `frontend/src/types.ts` | Todo / Filter 型 |
| `frontend/src/api.ts` | API クライアント |
| `frontend/src/App.tsx` | 追加・完了・削除・フィルタ |
| `frontend/src/styles.css` | スタイル |
| `.gitignore` | `node_modules/`, `.venv/`, `backend/data/` など |

## 4. CLI

```bash
python -m ryotaos code webapp \
  --spec "TODO管理アプリ。タスクを追加・完了・削除できる。" \
  --workspace todo-app \
  --title "My TODO" \
  --json
```

| オプション | 既定 |
|---|---|
| `--spec` | 必須。自然言語の仕様 |
| `--workspace` | `data/workspace` 配下。未指定なら仕様から slug |
| `--title` | `TODO App`。画面・README・API に反映 |
| `--force` | 既存ファイルがあっても上書き |
| `--json` | 結果を JSON で出力 |

終了コードは成功時 0、検証・生成エラー時 2。

## 5. 安全制約

- 出力先は `data/workspace` 配下に解決できるディレクトリのみ。
- 既存ファイルがある場合は `--force` なしで拒否する。
- タイトルは制御文字・引用符・`<>{}`・バッククォートを除去し、
  生成コードや HTML に埋め込んでも壊れないようにする。
- テンプレート置換は単一パスで行い、値の中のプレースホルダを再置換しない。
- 生成物に秘密情報・認証情報・`.env` は含めない。
- 外部サービスへの送信・モデルダウンロードは行わない。

## 6. 制限

- 生成できるのは TODO アプリの 1 種類のみ。
- 認証・権限・マイグレーション・本番デプロイは未実装。
- 生成後の実機起動（Docker / npm / uvicorn）は自動化しない。
- GUI からの実行やテンプレート選択は未実装。

## 7. テスト

```bash
python -m pytest tests/test_web_app_generator.py
```

- 生成ファイル・タイトル埋め込み・プレースホルダ残存なし
- 非 TODO 仕様・空仕様・既存ファイルの拒否と `--force`
- タイトルのサニタイズ
- CLI 配線とワークスペース内への出力
