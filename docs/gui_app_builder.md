# GUI App Builder

最終更新: 2026-12-19
Issue: #218

## 1. 目的

GUI 上で自然言語のアプリ要件を入力し、既存 Web App Generator で専用ワークスペースへ
TODO アプリまたは筋トレ管理アプリを生成して、画面構成・生成ファイル・検証状態を確認する。

## 2. 画面と操作

- URL: `GET /builder`（ナビゲーション「アプリ生成」）
- 入力項目:
  - 自然言語のアプリ要件（必須・最大2000文字。TODO/タスク または 筋トレ/fitness/workout を含む）
  - タイトル（任意・最大80文字。生成側で安全化）
  - 専用ワークスペース名（任意・最大80文字。指定時も slugify し `data/workspace` 配下に限定）
- 送信: `POST /builder`（`application/x-www-form-urlencoded`、最大16KB）
- 空欄のワークスペース名は `gui-builder-YYYYMMDD-HHMMSS` を自動生成し、既存名と衝突時は連番を付ける。
- 既存ファイルがあるワークスペースは上書きせずエラー（`--force` 相当なし）。

## 3. 結果表示

生成後、または `GET /builder` で最新レポート（`data/builder/*-builder-report.json`）を表示する。

| 区分 | 内容 |
|---|---|
| サマリ | タイトル、種類（todo/fitness）、生成ファイル数、ワークスペース、状態、生成時刻 |
| 画面構成 | ページ名、目的、セクション、根拠、一致キーワード、検出要件、生成機能 |
| 生成ファイル | ワークスペース内の相対ファイル一覧 |
| テスト結果 | 状態（GUIビルダーでは `未実行`）、チェック一覧、注記 |
| auto-fix 履歴 | 有効/無効、最大試行、状態、修正回数、成功/未修正件数、履歴、注記 |
| 起動状態 | 状態（GUIビルダーでは `未起動`）、URL、Health、注記 |
| エラー | 生成・検証エラー。なければ「エラーはありません」 |
| 承認待ち | `gui_operations.db` の承認待ち ID・操作・リスク・状態・作成・期限と Approval Center への導線 |

GUI ビルダーは生成のみを実行し、テスト・auto-fix・サーバー起動は行わない。
実テスト・auto-fix・起動確認は既存の `code e2e` で実行し、そのレポートと状態を確認する。
未実行の値を成功として推測補完しない。

## 4. 安全設計

- 生成先は `data_root/workspace` 配下の専用ワークスペースのみ。パス区切りは slugify で除去する。
- 既存ワークスペース・既存ファイルは変更しない。commit/push/PR、外部公開は行わない。
- POST は `/builder` のみ。他のパスへの POST/PUT/PATCH/DELETE/OPTIONS は従来どおり 405。
- Host は loopback のみ。`Origin` ヘッダがある場合は loopback Origin のみ許可する。
- リクエスト本文は16KB上限、UTF-8として解析し、入力・生成結果は既存 HTML エスケープを通す。
- 承認は既存 Approval Center（`/write`）で行い、この画面からは実行しない。
- レポートは `data/builder/<workspace>-builder-report.json` に保存し、読み取り時に DB を作成しない。

## 5. テスト

```bash
python -m pytest tests/test_gui_builder.py tests/test_gui_server.py
```

- 専用ワークスペース生成、画面構成・ファイル・未実行ステータス、レポート保存と最新表示
- 空仕様・未対応仕様・長文・既存ワークスペースの拒否
- ワークスペース名の slugify と自動一意生成
- `/builder` GET/POST、XSSエスケープ、既存POST 405、外部Origin 403
