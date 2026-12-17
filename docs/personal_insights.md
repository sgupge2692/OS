# Personal Insights

学習・集中・筋トレ・就活の既存 SQLite データを横断し、実測値だけを根拠に改善提案を返す読み取り専用の分析機能。

## 使い方

```bash
.venv/bin/python -m ryotaos insights
.venv/bin/python -m ryotaos insights --days 30 --today 2026-12-17
.venv/bin/python -m ryotaos insights --json
```

- `--days`: 集計期間（1〜365日、既定14日）
- `--today`: 基準日 `YYYY-MM-DD`（省略時は当日）
- `--json`: 機械可読な JSON を出力

## データ源

| ドメイン | DB | 利用する分析 |
|---|---|---|
| study | `study.db` | `core.study_analytics.analyze` |
| focus | `focus.db` | `FocusStore.analyze` |
| fitness | `fitness.db` | `core.fitness.fitness_analytics` |
| career | `career.db` | `CareerStore.summary` |

すべての DB を `readonly=True` で開き、存在しない DB は作成しない。書き込み・マイグレーション・既存データ変更は行わない。

## 出力

- `period`: 集計期間
- `readonly`: 常に `true`
- `domains`: ドメインごとの `available` / `status` / `source` / `metrics` / `evidence` / `warnings`
  - `status`: `ok`（記録あり）、`insufficient`（DBあり・期間内記録0件）、`unavailable`（DBなし・分析不可）
- `data_gaps`: 判断材料が不足しているドメインと理由
- `suggestions`: `key` / `priority` / `title` / `domains` / `evidence` / `action`
- `limitations`: 分析の前提とデータ不足の明示

## 提案ルール

- 提案には必ず `evidence` として実データの数値・件数を付ける。根拠のない提案は生成しない。
- ドメインが `ok` でない場合、そのドメインを根拠にした提案は行わない。
- ルールは決定論的で、因果関係・心理状態・将来予測は推定しない。
- 有効な提案がない場合は `insufficient_data` として判断を保留する。

## 主な提案

- 学習・就活の期限切れ／今日期限の整理
- 面接・ES期限と学習タスクの週次調整
- 集中セッションの完了率・中断回数に応じた改善または維持
- 学習記録があるのに集中記録がない場合の連携提案
- 筋トレと体調記録の併用、睡眠不足・高疲労日の強度調整

## GUI

読み取り専用の `/insights` ページから同じ分析結果（ドメイン別実測値、改善提案、データ不足、制約）を確認できる。書き込み・承認操作は行わない。

## 安全・制約

- 外部 API・LLM は使わない。
- ファイル変更・DB 更新・通知送信は行わない。
- 個人データはローカルのみで扱う。
