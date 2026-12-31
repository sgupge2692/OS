# Backup & Recovery

RyotaOS の SQLite データベースを、書き込み中でも壊さずにバックアップ・検証・復元・保持管理するための機能。
既定では追加のみ行い、既存 DB やファイルを上書きしない。

## 基本方針

- SQLite のバックアップは Online Backup API を使い、WAL / SHM を直接コピーしない。
- 復元前に `PRAGMA integrity_check` と SHA-256 でバックアップを検証する。
- 既存 DB の上書き復元では、先に現在の DB を `pre-restore` バックアップとして保存する。
- `restore` / `restore-files` / `prune` は既定で dry-run。実行には `--confirm` または `--apply` が必要。
- バックアップ先は既定で `data_root/backups/<backup_id>/`。ディレクトリは `0700`、ファイルは `0600` を目指す。
- 外部送信・クラウド同期・暗号化は行わない。バックアップには個人データが含まれるため、自分だけが読める場所に保管する。

## バックアップ対象

通常の `backup create` は `data_root` 直下の既知 DB と追加の `*.db` を取得する。

- 既知 DB: `study.db`, `fitness.db`, `career.db`, `focus.db`, `knowledge.db`, `jobs.db`, `gui_operations.db`, `improvement.db`
- `data_root` 直下にあり、ファイルである `*.db` も対象
- 存在しない DB は `manifest.json` の `missing_databases` に記録するだけで、失敗にはしない
- 0 行・テーブルのみの DB もファイルとしてバックアップする
- ディレクトリや `.db` 以外のファイルは対象外

ファイルも含める場合だけ `--include-files PATH` を明示する。ディレクトリは配下を再帰的に取得する。シンボリックリンクとバックアップ領域自身は拒否する。

## コマンド

```bash
# バックアップ作成（DBのみ）
.venv/bin/python -m ryotaos backup create --label "before study"

# 任意のファイル・ディレクトリも含める（opt-in）
.venv/bin/python -m ryotaos backup create --label "notes" --include-files ~/Documents/notes

# 一覧・履歴
.venv/bin/python -m ryotaos backup list
.venv/bin/python -m ryotaos backup list --json
.venv/bin/python -m ryotaos backup history

# 検証（manifest・サイズ・SHA-256・integrity_check）
.venv/bin/python -m ryotaos backup verify <BACKUP_ID>
.venv/bin/python -m ryotaos backup restore-test <BACKUP_ID>
```

`restore-test` は一時ディレクトリへ復元して DB の `integrity_check` を再確認する。実データには触れない。

### DB の復元

復元前に GUI と Watcher を停止する。書き込み中の復元は行わない。

```bash
# 1. まず計画だけ確認（dry-run）
.venv/bin/python -m ryotaos backup restore <BACKUP_ID>
.venv/bin/python -m ryotaos backup restore <BACKUP_ID> --db study.db

# 2. 実際に復元（既存DBがある場合は --replace が必要）
.venv/bin/python -m ryotaos backup restore <BACKUP_ID> --db study.db --replace --confirm

# 3. 全 DB を戻す場合
.venv/bin/python -m ryotaos backup restore <BACKUP_ID> --replace --confirm
```

- `--confirm` がない場合は dry-run。
- 既存 DB を上書きするには `--replace` も必要。
- 既存 DB がある場合、復元前に自動で `pre-restore:<BACKUP_ID>` バックアップを作る。
- 復元は一時ファイルへ SQLite 復元して検証してから原子的に置き換える。途中失敗時は置換済みの DB を戻す。
- `-wal` / `-shm` は復元時に退避・整理される。
- 復元後に GUI / Watcher を自動起動はしない。必要なら手動で起動する。

### ファイルの復元

```bash
# dry-run
.venv/bin/python -m ryotaos backup restore-files <BACKUP_ID> --source 0 --target ~/restore-notes

# 実行（既存ファイルを上書きする場合は --replace）
.venv/bin/python -m ryotaos backup restore-files <BACKUP_ID> --source 0 \
  --target ~/restore-notes --replace --confirm
```

`--source` は `manifest.json` の `file_sets[].index`。`--target` は利用者が指定する復元先ディレクトリ。バックアップ外を指すパスやシンボリックリンク経由の脱出は拒否する。既存ファイルの事前バックアップは自動作成しないため、必要なら先に `backup create` を実行する。

### 保持管理

```bash
# dry-run（既定は最新14件・30日保持）
.venv/bin/python -m ryotaos backup prune
.venv/bin/python -m ryotaos backup prune --keep-last 14 --keep-days 30

# 実際に削除
.venv/bin/python -m ryotaos backup prune --keep-last 14 --keep-days 30 --apply
```

- 最新 `--keep-last` 件と `--keep-days` 日以内のバックアップを保持する。両方を満たすものは残す。
- dry-run では削除しない。
- `apply` の結果は `history.jsonl` に記録する。
- 壊れた manifest のディレクトリは一覧に含めず、削除対象にもしない。

## 保存形式

```text
data_root/backups/
  history.jsonl
  <backup_id>/
    manifest.json
    databases/
      study.db
      ...
    files/
      <source_index>/
        <relative path>
```

- `backup_id`: `YYYYMMDDTHHMMSSZ-<8桁hex>`
- `manifest.json`: `schema_version`, DB / ファイルのサイズ・SHA-256・整合性、ラベル、欠損DB一覧
- `history.jsonl`: 作成・復元・ファイル復元・prune の追記ログ。作成履歴には manifest の SHA-256 を保存し、検証時に照合する
- `schema_version` は 1。未対応バージョンの manifest は検証・復元しない

例:

```bash
.venv/bin/python -m ryotaos backup create --label "before exam plan" --json
.venv/bin/python -m ryotaos backup verify 20261231T120005Z-ab12cd34 --json
.venv/bin/python -m ryotaos backup list --json
```

## 制限事項

- 定期自動実行（launchd 等）は未実装。必要なら手動または別スケジューラから `backup create` を呼ぶ。
- `config/`, `logs/`, 大学データ全体は自動対象ではない。必要なファイルは `--include-files` で明示するか、従来の `tar` でまとめて退避する。
- バックアップは暗号化しない。保存先の権限管理と端末のディスク暗号化に依存する。
- `restore` はサービス停止を自動検知しない。GUI / Watcher を停止した状態で実行する。
- 復元の事前バックアップは DB のみ。ファイル復元では手動で先にバックアップする。
- 保持期間・件数の既定値は 14 件 / 30 日。必要に応じて明示指定する。
