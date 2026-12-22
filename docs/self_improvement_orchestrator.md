# Self-Improvement Orchestrator

`services/self_improvement.py` は Execution Trace → Failure Pattern → Reliability
Analytics → Improvement Proposal → Approval までを 1 つの run として統合し、
状態を永続化して安全に再開する読み取り専用オーケストレータ。
改善提案の採用はユーザー承認まで待機し、GitHub Issue 作成・外部公開・本番デプロイ・
有料 API は行わない。

## 起動方法

```bash
.venv/bin/python -m ryotaos.cli agent self-improve --days 30 --limit 10
.venv/bin/python -m ryotaos.cli agent self-improve --days 7 --json
.venv/bin/python -m ryotaos.cli agent self-improve --resume <run_id> --json
```

## 段階（stage）

1. `execution_trace` — Execution Trace / Failure Learning を読み取り専用で走査
2. `failure_patterns` — 失敗パターンを検出
3. `reliability_analytics` — 7日/30日単位の信頼性指標を集計
4. `improvement_proposal` — 失敗パターンから Issue 下書きを生成
5. `approval` — ユーザー承認待ち（`awaiting_approval`）
6. `coding_agent` / `tests` / `review` / `pr` / `benchmark_comparison` — 承認後にのみ実行（未実行の間は `pending`）

## 状態の保存

- run ごとに `data/self_improvement/runs/<run_id>.json` へ保存する。
- 各 stage は `name` / `status` / `started_at` / `finished_at` / `detail` を持つ。
- `status` は `awaiting_approval` / `blocked` / `rejected` / `cancelled` / `completed`。
- 同じ run_id が既に存在する場合は再生成せず既存状態を返す。
- `safety` に `read_only_analysis` / `requires_user_approval` /
  `github_issue_created` / `external_publish` / `production_deploy` / `paid_api`
  を常に記録する。

## 安全な再開

`--resume <run_id>` は保存済み状態を読み込み、未実行の分析段階だけを補完する。

- `rejected` / `cancelled` / `completed` の run は変更せずそのまま返す。
- 欠損した分析段階は `skipped`（`resume_missing_stage`）として補完する。
- `failed` の分析段階は再実行せず `skipped`（`resume_skipped_failed_analysis`）とし、
  直前の詳細を `previous_detail` に保持する。
- 改善提案が欠損している run は `blocked` にして `SelfImprovementError` を返す。
- 承認待ちの run は承認状態を変更しない。承認・拒否は既存の承認フロー経由のみ。
- 同一 run の書き込みは `flock` で排他し、同時実行時は状態を書き換えず
  `SelfImprovementError` を返す。書き込みは一時ファイル + 置換で原子的に行う。
