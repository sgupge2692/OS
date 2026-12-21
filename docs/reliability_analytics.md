# Agent Reliability Analytics

`core/reliability_analytics.py` は Execution Trace と Failure Learning のログを
読み取り専用で集計し、Coding Agent の信頼性指標を 7 日 / 30 日単位で返す。

## 起動方法

```bash
.venv/bin/python -m ryotaos.cli agent reliability --days 7
.venv/bin/python -m ryotaos.cli agent reliability --days 30 --json
```

## 指標

- タスク成功率・失敗率（完了 / 終了済み実行）
- Tool 成功率、未登録 Tool 発生率
- `max_steps` 到達率
- Auto-fix 成功率（修正試行後に完了またはテスト成功した実行）
- 完了検証失敗率
- Error / Failure 分類別件数
- モデル別の実行数・成功率・失敗数・Tool 成功率・平均時間・平均トークン
- 総実行時間・平均実行時間、総トークン・平均トークン、Security 違反数

## 期間とサンプル

- `--days` は 7 または 30 を指定する。
- 各レポートは直前の同期間と比較する。
- 現在期間・前期間とも終了済み実行が 5 件未満の場合、傾向は断定せず
  `trends.available=false` と `サンプル不足` の理由を返す。
- ログが存在しない場合は空の集計を返し、ファイルや DB を作成しない。
- 破損行・未知イベントはスキップし、読み取り時に `normalize_event` で再利用する。
