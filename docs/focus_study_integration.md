# Focus × Study Integration

最終更新: 2026-12-17
Issue: #149

## 目的

既存の Focus System と学習タスク（StudyStore / Study Planner / Study Analytics）を連携し、学習タスクを選んで集中セッションを開始し、終了後にユーザーが完了確認して学習履歴を更新する。学習進捗は集中時間だけでは自動確定しない。

## フロー

1. `focus study tasks [--query 概論2]` で未完了タスクと推奨時間を確認する
2. `focus study start --query 概論2 --minutes 90`（または `--task-id`）で集中セッションを開始する
   - Focus セッションに `study_task_id` を保存する
   - タスク・学習履歴はまだ変更しない
3. 既存の `focus session interrupt` / `pause` / `resume` で中断を記録する
4. `focus session end` で集中セッションを終了する
   - 終了だけではタスク完了・学習履歴更新は行わない
5. `focus study review` で実集中時間・中断・残り目安・現在の学習履歴を確認する
6. ユーザーが完了/未完了を決めて明示確認する
   - 完了: `focus study finish --completed --confirm`
   - 未完了（繰越あり）: `focus study finish --not-completed --carryover-date 2026-12-18 --confirm`
   - 未完了（繰越なし）: `focus study finish --not-completed --confirm`

## 完了確認時の動作

- `--confirm` が無い場合は何も更新しない
- 実集中時間が 1 分以上なら `study_sessions` に学習履歴を追加する（教材・ページ範囲・メモは任意）
- `--completed`: ユーザー確認後に StudyTask を `done` にする
- `--not-completed` かつ `--carryover-date`: タスクを `open` のまま期限を繰越し、`estimated_minutes` を残り目安（推定 - 実集中、最低 1 分）へ更新する。`task_moves` に移動履歴を残す
- 同じ Focus セッションは一度しか結果確定できない（二重登録防止）
- `study_outcome`: `completed` / `not_completed` / `carried_over`

## Focus DB スキーマ v5

`focus_sessions` に以下を追加（既存 v4 DB は起動時マイグレーション）:

- `study_task_id`
- `study_session_id`
- `study_outcome`
- `carryover_task_id`

## GUI

`/focus` に読み取り専用の「Study 連携」セクションを追加し、未完了タスク候補と連携セッション（未確認/確定済み、タスク名）を表示する。操作は CLI または既存の承認フローで行う。

## 制約

- Focus DB と Study DB は別ファイルのため、完了確認処理は完全な分散トランザクションではない。入力検証を先に行い、同一セッションの再確定を禁止する
- 時間だけでタスクを完了にしない。自動完了フラグは常に `auto_completed: false`
- Study Planner の `plan_date` は変更せず、繰越は `due_on` と残り推定時間のみ更新する
- 外部送信・LLM は使用しない
