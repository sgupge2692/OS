# Web App Generator（MVP）

最終更新: 2026-12-19

## 1. 目的

自然言語の仕様から、ローカルで起動できるフルスタック TODO アプリまたは
筋トレ管理アプリを決定論的なテンプレートで生成する。

- LLM は使わず、再現性のある生成物を `data/workspace/<name>/` に出力する。
- RyotaOS 本体のリポジトリは書き換えない。
- 秘密情報・`.env` は生成しない。
- commit / push / PR / merge は自動実行しない。

## 2. 構成

| 要素 | 役割 |
|---|---|
| `services/web_app_generator.py` | 仕様判定・タイトル検証・テンプレート展開 |
| `ryotaos/coding_cli.py code webapp` | ワークスペース解決と CLI 出力 |

生成できるのは、`TODO` / `タスク` / `やること` などを含む TODO アプリと、
`筋トレ` / `fitness` / `workout` / `トレーニング` などを含む筋トレ管理アプリ。
それ以外の仕様は `WebAppError` で拒否する。

## 3. 生成物

| パス | 内容 |
|---|---|
| `README.md` | 起動方法・API・注意 |
| `compose.yaml` | backend / frontend の Docker Compose 定義（127.0.0.1 のみ公開） |
| `backend/.dockerignore` | `.venv` 等を Docker コンテキストから除外 |
| `backend/requirements.txt` | FastAPI / uvicorn |
| `backend/requirements-dev.txt` | pytest / httpx |
| `backend/Dockerfile` | backend コンテナ |
| `backend/app/db.py` | SQLite（stdlib `sqlite3`）接続と初期化 |
| `backend/app/schemas.py` | Pydantic スキーマ |
| `backend/app/main.py` | `/healthz` / `/api/health` と `/api/todos` CRUD |
| `backend/tests/test_api.py` | FastAPI `TestClient` の healthz / CRUD / 検証テスト |
| `frontend/.dockerignore` | `node_modules` / `dist` を除外 |
| `frontend/Dockerfile` | frontend コンテナ |
| `frontend/package.json` | React / Vite / TypeScript / Vitest |
| `frontend/tsconfig.json` | TypeScript 設定 |
| `frontend/vite.config.ts` | `/api` を backend へプロキシ |
| `frontend/index.html` | エントリ HTML |
| `frontend/src/main.tsx` | React ルート |
| `frontend/src/types.ts` | Todo / Filter 型 |
| `frontend/src/api.ts` | API クライアント |
| `frontend/src/filter.ts` | Todo フィルタ（純粋関数） |
| `frontend/src/filter.test.ts` | Vitest によるフィルタテスト |
| `frontend/src/App.tsx` | 追加・完了・削除・フィルタ |
| `frontend/src/styles.css` | スタイル |
| `.gitignore` | `node_modules/`, `.venv/`, `backend/data/` など |

筋トレ管理アプリ（`kind="fitness"`）は同じ構成で、以下を生成する。

- backend: `FITNESS_DB_PATH`（既定 `backend/data/fitness.db`）の SQLite に
  `workouts` テーブル（種目・重量・セット数・回数・実施日・メモ）を保存
- API: `GET /api/health`, `GET /healthz`, `GET/POST /api/workouts`,
  `PATCH/DELETE /api/workouts/{id}`
- frontend: 複数ページ（記録 / 履歴 / 分析）、記録の追加・編集・削除、履歴検索、フォーム検証、総ボリューム・最大重量、種目別の成長グラフ（SVG）、Vitest の `volume.test.ts` / `analytics.test.ts`
- `frontend/src/ProgressChart.tsx`: 最大重量の折れ線とボリュームのバーを表示する依存なし SVG グラフ
- `frontend/src/analytics.ts`: 種目・日付別の最大重量/ボリューム集計（純粋関数）
- API: `GET /api/workouts/progress` で種目・日付別の最大重量とボリュームを返す（成長グラフ用）
- `compose.yaml` / Dockerfile: `FITNESS_DB_PATH=/data/fitness.db`、loopback のみ公開
- README: 複数ページ、バリデーション、成長グラフ、API、テスト、ローカル起動確認、`code e2e` の自動修正手順を記載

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
| `--title` | TODO は `TODO App`、筋トレ管理は `筋トレ管理`。画面・README・API に反映 |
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

- 生成できるのは TODO アプリと筋トレ管理アプリの 2 種類のみ。
- 認証・権限・マイグレーション・本番デプロイは未実装。
- TODO の生成物は `scripts/webapp_e2e.py`、両方の生成物は
  `code e2e` で検証できる（詳細: `docs/web_app_generator_e2e.md`,
  `docs/coding_agent_e2e.md`）。
- GUI からの実行やテンプレート選択は未実装。

## 7. テスト

```bash
python -m pytest tests/test_web_app_generator.py
```

- 生成ファイル・タイトル埋め込み・プレースホルダ残存なし
- 非対応仕様・空仕様・既存ファイルの拒否と `--force`
- 筋トレ管理テンプレートの生成と秘密情報プレースホルダ不在
- 筋トレ管理の複数ページ・フォーム検証・成長グラフ・分析テスト・`/api/workouts/progress`・README の起動確認手順
- タイトルのサニタイズ
- CLI 配線とワークスペース内への出力
- 生成テンプレートの backend pytest 4 passed、frontend Vitest 4 passed、`tsc --noEmit` / `vite build` 成功（2026-12-19、既存 node_modules と backend venv を使用した一時ワークスペース検証）


## 要件からの画面構成生成

`generate_web_app` は仕様のキーワードから画面構成を決定論的に生成し、`WebAppResult.screen_plan` と README に記録する。

- `pages`: ページキー・タイトル・目的・セクション・一致キーワード・根拠（`requirements-keywords` / `template-default`）
- `matched_requirements`: 検出した要件（例: 種目登録、セット・重量・回数記録、トレーニング履歴、成長グラフ、SQLite保存）
- `features`: 生成する機能（CRUD、フォーム検証、API接続、テスト、エラー自動修正、README、ローカル起動、Docker Compose等）

筋トレ管理テンプレートは記録 / 履歴 / 分析の3ページ、TODOテンプレートはタスク管理ページを返す。`code e2e` のレポートには `auto_fix`（有効/無効、最大修正回数3、実行結果、失敗検出・エラー取得・再テスト・成功/未修正件数、`workspace_only=true`、`safety_rules_relaxed=false`）を記録する。
