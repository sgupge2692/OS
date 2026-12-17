# Adaptive Focus（Phase 2・ローカル提案）

最終更新: 2026-12-17

## 1. 目的と原則

Focus の記録から「時間帯別の集中」「アプリ切り替え」「休憩からの復帰時間」「目標達成」を分析し、根拠付きの改善提案を返す。
**提案は仮説であり、自動適用しない。** 設定変更はユーザーが確認した場合だけローカル設定へ保存する。アプリの強制終了・制限・OS 設定変更は行わない。

## 2. データ（Focus DB スキーマ v3）

- `focus_app_switches`: `from_app`, `to_app`, `session_id`, `occurred_at`。記録には `focus consent enable --confirm` の明示同意が必要
- `focus_settings`: 単一行（id=1）。`session_minutes`, `break_minutes`, `preferred_start_hour`, `app_warning_enabled`, `suggestion_id` を保持。`app_warning_enabled` は開始前の警告表示のみで強制制限ではない
- v1/v2 の既存 DB は起動時に v3 へ追加テーブルのみで移行し、既存データを削除しない
- `analyze()` の追加項目:
  - `time_of_day`: Asia/Tokyo の午前・午後・夕方・夜間ごとのセッション、集中時間、平均、中断
  - `app_switches`: 切り替え回数と上位ペア
  - `break_return`: 一時停止から再開までの復帰時間の件数・平均・中央値・最小・最大
  - `goal_progress`: 期間内達成日数、期間達成率、週次達成率
- アプリ名・切り替えログはローカル DB のみに保存し、外部送信しない

## 3. CLI

```bash
python3 -m ryotaos focus consent enable --confirm
python3 -m ryotaos focus app switch --from-app "VS Code" --to-app "YouTube" \
  --occurred-at "2026-12-16T09:20:00+09:00"
python3 -m ryotaos focus adaptive show --days 7 --today 2026-12-16
python3 -m ryotaos focus adaptive apply --suggestion-id break_45_10 --confirm
```

- `adaptive show` は根拠・提案理由・`requires_user_approval: true`・`automatic_changes: false` を表示する
- `adaptive apply` は `--confirm` なしでは失敗し、設定を変更しない
- 提案 ID の例: `break_45_10`, `task_split`, `sns_warning`, `start_time`, `start_small`

## 4. GUI と承認フロー

- `/focus` に Adaptive Focus の時間帯別表、アプリ切り替え上位、休憩復帰、目標達成、提案理由を表示する（読み取り専用）
- `/write/focus` に「この提案を確認して適用」フォームを追加し、`focus.adaptive.apply` を Approval-first Write で作成する
- `focus.adaptive.apply` もプレビュー → 承認 → 一回限りのトークンで実行され、`--enable-focus-write` の loopback モードでのみ実行される
- 同じセッション/CSRF/Origin 検証を通り、非 Focus 操作は拒否される

## 5. 今後の拡張

- Phase 3 Focus Experiment で提案の前後比較を行う
- macOS のアプリ制限は別 Issue（Phase 4）で調査のみ行い、OS API・権限・緊急解除手段の検証とユーザー承認なしに実装・有効化しない
