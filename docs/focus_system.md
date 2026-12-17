# Focus & Behavior Optimization System（Soft Focus MVP）

最終更新: 2026-12-17

## 1. 目的

集中セッション・学習目標・同意ベースのアプリ使用ログ・中断・振り返りを
ローカルの `data/focus.db` に記録し、期間分析とルールベースの改善提案を行う。

- Soft Focus として記録・分析・提案のみを行う。アプリの強制終了・強制制限はしない
- アプリ使用ログは明示的な同意（`--confirm`）後のみ収集する。同意を撤回しても既存ログは削除しない
- LLM・有料 API・外部送信は使わない。既存データの削除も行わない
- macOS のアプリ制限は Screen Time / FamilyControls 等の権限・API 制約を確認後に別 Issue で扱う

## 2. 構成

| 要素 | 役割 |
|---|---|
| `core/focus.py` | SQLite 永続化、検証、セッション、分析、提案 |
| `ryotaos/focus_cli.py` | `focus` サブコマンドの解析・表示 |
| `ryotaos/cli.py` | `focus` コマンドの登録とエラーハンドリング（終了コード 2） |

## 3. 保存データ（`focus.db`）

| テーブル | 内容 |
|---|---|
| `focus_goals` | 日次/週次の学習目標。最新の目標を参照する |
| `focus_consent` | アプリ使用ログの同意状態（1 行のみ） |
| `focus_sessions` | トピック、予定/実時間、状態（active/completed/abandoned）、振り返り、評価 1〜5 |
| `focus_interruptions` | セッション中の中断理由・カテゴリ（internal/external/notification/other） |
| `focus_app_usage` | 同意後のアプリ使用ログ。分類は study/communication/entertainment/other |

日付は `YYYY-MM-DD`、日時は ISO 形式（タイムゾーンなしは UTC 扱い、保存は UTC）。

## 4. CLI

```bash
# 目標
python3 -m ryotaos focus goal set --daily-minutes 60 --weekly-minutes 300 \
  --subject "OS" --default-session-minutes 45 --description "試験対策"
python3 -m ryotaos focus goal show

# アプリ使用ログの同意（--confirm 必須）
python3 -m ryotaos focus consent status
python3 -m ryotaos focus consent enable --confirm
python3 -m ryotaos focus consent disable
python3 -m ryotaos focus app log YouTube --minutes 20 --category entertainment
python3 -m ryotaos focus app list --days 7

# 集中セッション
python3 -m ryotaos focus session start --topic "OS" --goal-minutes 45
python3 -m ryotaos focus session pause
python3 -m ryotaos focus session resume
python3 -m ryotaos focus session interrupt --reason "通知" --category notification
python3 -m ryotaos focus session end --minutes 40
python3 -m ryotaos focus session reflect --note "集中できた" --rating 4
python3 -m ryotaos focus session list --status completed

# 状況・分析・提案
python3 -m ryotaos focus status
python3 -m ryotaos focus analyze --days 7
python3 -m ryotaos focus suggest --days 7
```

すべてのコマンドは `--json` で JSON 出力できる。エラーは日本語メッセージを stderr に出し終了コード 2。

## 5. 分析と提案

`focus analyze` は期間内の以下を返す。

- 完了/放棄セッション数、集中時間、平均セッション時間、完了率
- 日別・トピック別の集中時間
- 中断回数、1 セッションあたりの中断、理由別・カテゴリ別の中断
- 振り返り件数と平均評価
- アプリ使用時間の合計・アプリ別・カテゴリ別
- 目標と当日の進捗率

`focus suggest` は決定論的ルールで Soft Focus の提案を返す。

- セッション未記録なら 25 分セッションを提案
- 目標未設定なら設定を提案、未達なら残り時間を提示
- 1 セッションあたり中断 1.5 回以上、完了率 70% 未満、娯楽系アプリ使用、平均評価 3 未満を検知
- `soft_focus.enforce_app_blocking` は常に `false`。推奨セッション時間（25〜50 分・5 分刻み）と休憩 5 分を返す
