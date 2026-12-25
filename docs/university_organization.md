# University Organization (P0/P1 + 命名・Manifest)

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

- `manifest.json`: スキャンしたファイルのメタデータと命名情報（絶対パスはローカルのみ、Git 管理外）
- `duplicates.json`: 全スキャンファイルの SHA-256 による重複グループ（0 バイトはグループ対象外）。削除はしない
- `plan.json`: `move` / `review` / `skip_duplicate` の移動計画（`read_only: true`, `executed: false`）

## 命名規則

ファイル名を次の形式に統一する。

```text
科目名_第XX回_PartXX_資料種類.拡張子
```

例:

```text
オペレーティングシステム_第11回_Part03.mp4
オペレーティングシステム_第11回_Part03_文字起こし.txt
オペレーティングシステム_第11回_Part03_字幕.srt
オペレーティングシステム_第11回_Part03_音声.m4a
```

- 動画は資料種類の接尾辞を付けず、元の拡張子を維持する。
- 文字起こしは `_文字起こし.txt`、字幕は `_字幕.srt` / `_字幕.vtt`、音声は `_音声.<拡張子>` とする。
- 科目は `courses.json` のパターンで一意に判定できた場合だけ確定する。
- 講義回・年度・Part はファイル名または Transcripts のディレクトリ名にある明示情報だけを使う。
  - 例: `Tp11-2020-1` は講義回 11・年度 2020・Part 1 として読む。
  - `Tp7 2020 Video` のように Part が数値でない場合は Part を推測せず `review` にする。
  - `第XX回` / `PartXX` / `20XX年度` を含む既存命名も同じ規則で読む。
- 科目・講義回・Part・年度・資料種類のいずれかが不足・不明な場合は `proposed_filename` を `null` にし、`review_required: true` とする。年度は提案ファイル名には含めないが、Manifest の来歴情報として必須確認する。
- 移動先に同名ファイル、または同じ元ファイル名の既存ファイルがある場合は上書きせず `review` にする。

## Manifest の命名フィールド

`manifest.json` の `files[]` と `plan.json` の `actions[]` に次の情報を保存する。

- `original_filename`
- `proposed_filename`
- `course`
- `course_name`
- `lecture_number`
- `part_number`
- `academic_year`
- `artifact_type` (`video` / `audio` / `transcript` / `subtitle`)
- `source_path`
- `destination_path`
- `sha256`
- `review_required`
- `review_fields`（不足・要確認の項目。例: `lecture_number`, `part_number`, `academic_year`, `destination_conflict`, `structure`）

## 安全ルール

- 実データへの移動・削除・リネーム・上書きは行わない。
- シンボリックリンクは追跡しない。隠しファイル・ネストした Git リポジトリは除外する。
- 科目判定は `courses.json` のパターンと NFKC 正規化のみ。曖昧・不明は `review` にして推測しない。
- 移動先に同名ファイルがある場合は上書きせず `review` にする。
- レポート出力先に `university_root` / `downloads_dir` / 旧 `data_root/university` は指定できない。
- 実移動（P2）は計画確認とユーザー承認後に別途実施する。

## GUI

`/university` で計画を表示する。`data_root/university_organization/plan.json` があれば保存済みレポートを読み込み、なければライブで読み取り専用スキャンする。POST は受け付けない。

表示項目は操作・科目・変更元・元ファイル名・提案ファイル名・年度・講義回・Part・資料種類・保存先・判定理由・要確認項目。文字起こしは従来どおり `transcripts/` 配下の `.txt` として配置するため、要約・ノート・Anki 候補などの Study 系 Skill から利用できる。
