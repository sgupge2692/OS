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

## Adaptive Planning

評価済み（EVALUATED）で結果が期待方向と一致した実験だけを根拠に、翌週以降の学習計画への小さな調整案を保存する。
計画そのものは `plan-adjust` では変更しない。

- 対象: 有効な学習計画1件（`--plan-id` で指定、未指定なら最新の有効計画）
- 調整: 1日の学習時間を10%相当（1〜10分）だけ増やす。上限180分、増分は最大10分
- 効果不明・期待と不一致・計画へ直接対応しない指標・180分上限の場合は調整案を作らない
- 状態: `PROPOSED` → `APPLIED` / `REJECTED`。`UNIQUE(experiment_id, plan_id, adjustment_type)` で重複生成を防止
- 変更前の計画全体と変更後の計画（適用時は新リビジョン全体）を `plan_adjustments` に保存
- 適用は `improvement.plan.apply`、拒否は `improvement.plan.reject` の Approval-first Write 経由のみ
- 適用時に対象計画が変更されていれば「再プレビューが必要」として拒否する
- 適用すると既存の `replan` で新リビジョンを作成し、旧計画を `superseded` にする

```bash
.venv/bin/python -m ryotaos improvement plan-adjust --plan-id <plan_id> --today 2026-12-17
.venv/bin/python -m ryotaos improvement plan-adjustments --status PROPOSED
.venv/bin/python -m ryotaos improvement plan-adjustment-show <adjustment_id>
```

## 自然言語・Skill 連携

`personal.improvement` は改善システムの読み取り専用 Skill。Main Agent から以下の自然言語で参照できる。

- 今週の勉強どう？ → 横断分析（Personal Insights、7日）
- 行動パターン → 行動分析
- 先週と比較 → 行動分析（14日）
- 改善提案 → 提案一覧
- 実験結果 → 実験一覧（ID指定時は実験詳細）
- 適応計画 → 計画調整案一覧

自然言語の操作案は `agent propose` / GUI `/write/agent/propose` から作成でき、
提案の採用・拒否、実験の開始・終了・評価、計画調整案の適用・拒否を構造化 payload に変換する。
操作案の作成時点では `improvement.db` を変更せず、スキーマ検証後に既存のプレビュー・承認・実行フローへ渡す。

- 対象IDを明示するか、DB内で一意に特定できる場合だけ操作案を有効にする
- 候補が複数・対象なし・状態遷移が不正な場合は推測せず確認質問を返す
- 実行は `improvement.*` の Approval-first Write 経由のみで、二重実行は承認トークン消費により拒否される
- GUI アシスタントと CLI は分析・提案根拠・実験比較・計画調整案を日本語で表示する。E2E は一時DBで分析から承認付き計画変更まで確認する

## データ

`data/improvement.db` の `improvement_proposals` / `improvement_experiments` /
`plan_adjustments` テーブルを使用する。
外部送信・LLM・通知は行わない。個人データはローカルのみ。

実データでの開始手順と7日間の検証計画は `docs/improvement_real_use.md` を参照する。
