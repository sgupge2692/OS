# Web App Generator E2E 検証

最終更新: 2026-12-19

## 1. 目的

テンプレート生成した TODO アプリを実際に構築・起動し、生成物が
ローカルで動作することを確認する。外部公開はせず loopback のみを使う。
筋トレ管理アプリは `code e2e --task "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って"`
で同じ検証に加えて Multi-Agent ワークフローのレビュー保存まで確認する。

## 2. 再現方法

```bash
python scripts/webapp_e2e.py --workspace webapp-e2e-script
```

Docker を省略する場合:

```bash
python scripts/webapp_e2e.py --workspace webapp-e2e-script --skip-docker
```

スクリプトは `data/workspace/<workspace>` に生成し、以下を順に検証する。

- ワークスペース外への書き込み拒否（`../` を含む指定を拒否）
- 既存プロジェクトの上書き防止（`--force` なしで拒否）
- backend の venv 作成・依存インストール・pytest
- frontend の `npm install`・`npm test`・`npm run build`
- FastAPI を `127.0.0.1:8000` で起動し `/healthz` と SQLite CRUD
- 任意で `docker compose up --build -d`、`/healthz` と画面タイトル確認後に `down`

## 3. 実機検証結果（2026-12-17）

専用ワークスペース `data/workspace/webapp-e2e` で手動検証し、
`data/workspace/webapp-e2e-script` で自動スクリプトを確認した。

| 項目 | 結果 |
|---|---|
| プロジェクト生成 | 成功（23 ファイル） |
| 上書き防止 | `--force` なしで終了コード 2、既存ファイル維持 |
| ワークスペース外拒否 | `../escape-e2e` を終了コード 2 で拒否 |
| Python 依存インストール | 成功（FastAPI / uvicorn / pytest / httpx） |
| API テスト | 3 passed（`/healthz`、CRUD、検証・404） |
| `npm install` | 成功（104 packages） |
| フロントエンドテスト | Vitest 3 passed |
| React ビルド | `tsc --noEmit && vite build` 成功 |
| FastAPI 起動 | `127.0.0.1:8010` で起動、`/healthz` = `{"status":"ok"}` |
| SQLite CRUD | 追加・一覧・更新・削除を確認 |
| Docker Compose 起動 | backend / frontend ビルド・起動成功 |
| Docker `/healthz` | `127.0.0.1:8000/healthz` = `{"status":"ok"}` |
| Docker frontend | `127.0.0.1:5173` が 200、タイトル `E2E TODO` |
| 公開ポート | `127.0.0.1:8000` / `127.0.0.1:5173` のみ |

終了後は `docker compose down` を実行し、生成ワークスペースは削除せず保持する。

## 4. 補足

- 生成直後の `frontend` は `node_modules` を含まない。`npm install` は初回のみ必要。
- `npm audit` は Vite 系の開発依存で警告を出す場合がある。本番公開を目的としない MVP では
  `npm audit fix --force` を自動適用しない。
- `/healthz` は死活監視用、`/api/health` はアプリ情報付きのヘルスチェック。
- 外部公開・認証・本番デプロイは対象外。


## 5. 筋トレ管理テンプレート強化後の検証（2026-12-19）

新しい筋トレ管理テンプレートを一時ワークスペースへ生成し、既存の frontend `node_modules` と backend `.venv` を再利用して検証した。

| 項目 | 結果 |
|---|---|
| 生成ファイル | 28 |
| backend pytest | 4 passed（healthz / CRUD / 検証・404 / progress） |
| frontend Vitest | 4 passed（volume 2 / analytics 2） |
| TypeScript | `tsc --noEmit` 成功 |
| React build | `vite build` 成功 |
| ローカル起動 | `uvicorn` を 127.0.0.1 で起動し `/healthz`・記録作成・`/api/workouts/progress` を確認 |
| 複数ページ | 記録 / 履歴 / 分析のナビゲーション |
| CRUD・検証 | 作成・編集・削除、クライアント/サーバー双方のバリデーション |
| 成長グラフ | 種目別の最大重量ラインとボリュームバー（SVG） |
| API | `/api/workouts/progress` が種目・日付別の最大重量/ボリュームを返す |
| README | 起動・テスト・API・ローカル起動確認・自動修正手順 |

`code e2e` は生成後に Coding Agent でバックエンドのテスト失敗を最大3回まで自動修正し、backend/frontend テスト、ビルド、ローカル起動、Docker Compose を順に検証する。既存データ・既存ワークスペースは変更しない。
