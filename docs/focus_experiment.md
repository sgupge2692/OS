# Focus Experiment（Phase 3・自己比較）

最終更新: 2026-12-17

## 1. 目的と注意

条件 A / B の集中記録を比較し、改善仮説を検証するためのローカル実験機能。
比較結果は **自己記録の傾向** であり、因果効果を主張しない。`compare_experiment()` は常に `conclusive: false` を返し、各条件 3 回以上を「データ十分」の目安とするが、それでも結論を断定しない。

## 2. データ（Focus DB スキーマ v4）

- `focus_experiments`: 実験名、仮説、条件 A/B の名前、主要指標、状態、作成/更新日時
- `focus_experiment_runs`: 実験ID、条件 (`a`/`b`)、関連セッションID（任意）、実施日、集中時間、中断回数、進捗率 (0〜100)、主観的集中度 (1〜5)、疲労度 (1〜5)、メモ
- v1〜v3 の既存 DB は起動時に追加テーブルのみで v4 へ移行し、既存データを削除しない
- 実験記録は追記専用で、Focus セッションや他のドメイン DB を変更しない

## 3. 比較指標

| 指標 | 内容 | 高い方が良い |
|---|---|---|
| `focus_minutes` | 集中時間（分） | はい |
| `interruptions` | 中断回数 | いいえ |
| `progress_pct` | 進捗率（%） | はい |
| `focus_rating` | 主観的集中度（1〜5） | はい |
| `fatigue` | 疲労度（1〜5） | いいえ |

`compare_experiment()` の出力:

- `counts`: 条件別・合計の記録数
- `by_variant`: 条件別の各指標平均
- `deltas`: 各指標の B − A
- `primary_metric`, `primary_delta`, `direction` (`a_better`/`b_better`/`tie`/`insufficient`)
- `sufficient_data`, `conclusive: false`, `interpretation`, `disclaimer`

## 4. CLI

```bash
python3 -m ryotaos focus experiment create --name "朝 vs 夜" \
  --hypothesis "朝の方が集中できる" --variant-a "朝" --variant-b "夜"
python3 -m ryotaos focus experiment list

# 終了済みセッションから集中時間・中断回数を自動取得
python3 -m ryotaos focus experiment record --experiment-id <id> --variant a \
  --session-id <session_id> --progress-pct 80 --focus-rating 4 --fatigue 2

# 手動記録
python3 -m ryotaos focus experiment record --experiment-id <id> --variant b \
  --minutes 40 --interruptions 1 --progress-pct 70 --focus-rating 4 --fatigue 2

python3 -m ryotaos focus experiment compare <id>
python3 -m ryotaos focus experiment compare <id> --json
```

- 進行中のセッションは実験記録に使えない（先に終了する）
- `progress_pct` は 0〜100、`focus_rating`/`fatigue` は 1〜5
- 各コマンドで `--json` 出力に対応

## 5. GUI と承認フロー

- `/focus` の Focus Experiment セクションに実験一覧、記録数、主要指標の差、データ十分フラグ（常に「結論断定: いいえ」）、解釈と注意書きを表示する（読み取り専用）
- `/write/focus` から実験作成と記録追加ができ、`focus.experiment.create` / `focus.experiment.record` を Approval-first Write で作成する
- 実行は `--enable-focus-write` の loopback モードかつプレビュー → 承認 → 一回限りのトークンが必要。非 Focus 操作は拒否される
- 個人の実験データはローカル DB のみで、外部送信しない
