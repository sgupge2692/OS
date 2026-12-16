# Agent Control Center（読み取り専用）

最終更新: 2026-12-16

## 1. 目的

Agent と講義ジョブの稼働状況、承認待ち操作、実行履歴、エラーを1画面で確認できるようにする。
本フェーズは読み取り専用で、Agent の停止・再開、承認、設定変更は行わない。

## 2. 表示内容

| 区分 | 内容 | データソース |
|---|---|---|
| Agent 状態 | Main Agent / Coding Agent / Downloads Watcher の状態・最終実行・Skill | `logs/agent_executions.jsonl`、git 状態、launchd 状態 |
| 実行中ジョブ | 変換・文字起こし・整理中の講義ジョブ | `data/jobs.db`（`mode=ro`） |
| 承認待ち | 操作 ID、種別、リスク、状態、期限 | `data/gui_operations.db`（`mode=ro`） |
| 実行履歴 | Main Agent の直近実行（Skill、結果、読み取り/書き込み） | `logs/agent_executions.jsonl` |
| エラー | Agent / Job / Approval の失敗・要確認 | 各ストアの読み取り |
| 導線 | Approval Center / Audit Dashboard | 既存 `/write`、`/write/audit` |

承認待ちの payload や個人データ本文は表示しない。件数・ID・種別・状態・時刻に限定する。

## 3. 安全設計

- 既存 SQLite は `mode=ro` と `PRAGMA query_only=ON` で読み取る。
- 存在しない DB は作成しない。
- ログ・DB・ファイル・外部サービスを変更しない。
- GUI は loopback bind と Host 制限を維持する。
- 承認待ちの詳細・承認・監査は既存のログイン付き Approval Center で行う。

## 4. 停止・再開の設計

停止・再開は Agent Control Center から直接実行しない。既存の Approval-first Write に操作として登録し、次の流れを必須にする。

1. 対象 Agent / ジョブ ID、現在状態、影響範囲をプレビューする。
2. リスクを `medium` 以上として明示承認を要求する。
3. 承認トークンは原子的に一度だけ消費する。
4. 実行直前に TOCTOU スナップショットを再確認する。
5. 実行結果とエラーを監査ハッシュチェーンに記録する。
6. 失敗・不明時は自動再試行せず、`EXECUTION_UNKNOWN` としてユーザー確認に回す。

将来の操作種別（未実装）:

| 操作 | リスク | 備考 |
|---|---|---|
| `agent.job.stop` | medium | 実行中ジョブを安全に停止。出力は削除しない。 |
| `agent.job.resume` | medium | 停止済みジョブを再開。二重実行を防ぐ。 |
| `agent.watcher.pause` | medium | Watcher の新規検出のみ停止。既存データは変更しない。 |

認証変更、外部公開、破壊的データ操作、初回の書き込み有効化は引き続きユーザー承認必須とする。

## 5. 自動マージ条件

以下をすべて満たす場合のみ自動マージ対象にする。

- 表示のみで、ドメイン DB への書き込み・認証変更・外部通信を含まない。
- `ruff check .`、`pytest`、Docker test / compose smoke が成功する。
- 既存の loopback 制限と読み取り専用 API を維持する。

停止・再開の実行、認証変更、外部公開、破壊的データ操作は自動マージ対象外とし、ユーザー承認を必須にする。

## 6. 非目標

- Agent の実際の停止・再開
- 複数 Agent の会議・役職管理
- 認証方式の変更
- 外部公開
- モバイル PWA 対応（別 Issue）
- Local Coding Agent（別 Issue）
