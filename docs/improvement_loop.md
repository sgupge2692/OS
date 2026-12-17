# Personal Improvement Loop

行動分析の実測値から改善提案を生成し、採用・拒否・変更・実験状態を管理する仕組み。

## フロー

```
行動ログ → Behavior Analysis → 改善提案（PROPOSED）
  → 承認フローで採用（ACCEPTED）または拒否（REJECTED）
  → 実験開始（ACTIVE） → 実験終了（COMPLETED） → 効果検証（EVALUATED）
```

## 提案フィールド

`proposal_id`, `title`, `description`, `target_metric`, `baseline`,
`proposed_change`, `expected_direction`, `evidence`, `confidence`,
`status`, `created_at` と各状態の日時・決定メモ。

## CLI

```bash
.venv/bin/python -m ryotaos improvement generate --days 14 --today 2026-12-17
.venv/bin/python -m ryotaos improvement list --status PROPOSED
.venv/bin/python -m ryotaos improvement show <proposal_id>
.venv/bin/python -m ryotaos improvement generate --json
```

`generate` は `improvement.db` に提案を保存する。`list` / `show` は読み取り専用。
CLI には採用・拒否・更新コマンドを置かない。

## Approval-first Write

採用・拒否・変更は `ApprovalFlow` の以下の操作として登録される。

- `improvement.proposal.accept`
- `improvement.proposal.reject`
- `improvement.proposal.update`

通常は Dry-run で動作し、`gui --enable-improvement-write` を明示した loopback 起動時のみ
`improvement.db` に反映する。承認トークンは一度だけ使用でき、二重実行は拒否される。
対象DBがプレビュー後に変更された場合は再プレビューが必要になる。

## 生成ルール

- Behavior Analysis の `status: ok` の実測値だけを根拠にする。
- 集中時間帯、1セッションあたりの中断回数、計画達成率、予定と実績の比から決定論的に生成する。
- 同じ提案は `source_key` で重複生成しない。
- データ不足時は提案を生成せず `insufficient_data` を返す。
- 因果関係を保証しない。確信度はサンプル数に応じて `low` / `medium` とし、`high` は自動付与しない。

## 改善実験

採用済み提案を一定期間試し、開始前と同じ長さの期間の実測値と比較する。

- `improvement_proposals`: 提案と状態
- `improvement_experiments`: 実験条件、期間、開始前スナップショット、交絡要因、比較結果
- 期間は 1〜90 日（既定14日、7日も指定可能）。終了予定日より前には終了できない
- 実験開始時に開始前の同じ日数分の指標と交絡要因を読み取り専用で保存する
- 比較指標: 集中時間、セッションあたり中断、学習ページ数、計画達成率、予定/実績比、完了率、主観的集中度、疲労度
- 両期間とも集中または学習セッションが3件未満なら `effect: unknown`（効果不明）
- 結果は `consistent_with_expectation` / `not_consistent` / `no_clear_change` / `unknown` のみで、因果関係は主張しない（`causality_claimed: false`）
- 交絡要因としてユーザーメモ、科目、睡眠時間、疲労度、曜日を可能な範囲で記録する

### 実験操作（Approval-first Write）

- `improvement.experiment.start`
- `improvement.experiment.finish`
- `improvement.experiment.evaluate`

### 参照 CLI

```bash
.venv/bin/python -m ryotaos improvement experiments --status COMPLETED
.venv/bin/python -m ryotaos improvement experiment-show <experiment_id>
```

## データ

`data/improvement.db` の `improvement_proposals` テーブルのみを使用する。
外部送信・LLM・通知は行わない。個人データはローカルのみ。
