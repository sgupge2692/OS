# University Organization (P0/P1)

大学データの整理計画を **読み取り専用** で作成する機能。実ファイルの移動・削除・リネーム・上書きは行わない。

## 設定

- `university_root`: 大学データの正本ルート。未指定時は `data_root/university`。
- `downloads_dir`: 取り込み候補を探す Downloads。
- `config/courses.json`: 科目名・slug・ファイル名パターン。NFKC 正規化して先頭一致で判定する。
- `config/university_layout.json`: 科目 slug と既存の科目フォルダの対応表。`subdirs` で標準サブフォルダ名を既存の日本語フォルダへ読み替えられる。
- `watcher.auto_move`: 既定は `false`。Watcher が原本を自動移動しない。

## CLI

```bash
python3 -m ryotaos university plan          # 読み取り専用で計画を表示（ファイル書き込みなし）
python3 -m ryotaos university plan --json
python3 -m ryotaos university scan          # JSON レポートを保存
python3 -m ryotaos university scan --json
```

`scan` の出力先は既定で `data_root/university_organization/`。

- `manifest.json`: スキャンしたファイルのメタデータ（絶対パスはローカルのみ、Git 管理外）
- `duplicates.json`: 同一サイズ候補を SHA-256 比較した重複グループ。削除はしない
- `plan.json`: `move` / `review` / `skip_duplicate` の移動計画（`read_only: true`, `executed: false`）

## 安全ルール

- 実データへの移動・削除・リネーム・上書きは行わない。
- シンボリックリンクは追跡しない。隠しファイル・ネストした Git リポジトリは除外する。
- 科目判定は `courses.json` のパターンと NFKC 正規化のみ。曖昧・不明は `review` にして推測しない。
- 移動先に同名ファイルがある場合は上書きせず `review` にする。
- レポート出力先に `university_root` / `downloads_dir` / 旧 `data_root/university` は指定できない。
- 実移動（P2）は計画確認とユーザー承認後に別途実施する。

## GUI

`/university` で計画を表示する。`data_root/university_organization/plan.json` があれば保存済みレポートを読み込み、なければライブで読み取り専用スキャンする。POST は受け付けない。
