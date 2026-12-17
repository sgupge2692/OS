# Focus GUI（Phase 1）

最終更新: 2026-12-17

## 1. 目的

既存の Focus System を再利用し、ローカルの Web GUI から集中セッションと目標を操作・閲覧できるようにする。
書き込みは既存 Approval-first Write のプレビュー → 承認 → 実行を必ず経由する。

## 2. 起動方法

```bash
# 読み取り専用（/focus で状態・履歴・分析を表示）
python3 -m ryotaos gui

# Approval-first Write を Dry-run で有効化（ドメインDBは変更しない）
python3 -m ryotaos gui --enable-dry-run

# Focus 操作だけを承認後に focus.db へ反映する（loopback 限定）
python3 -m ryotaos gui --enable-focus-write
```

- `--enable-focus-write` は `--enable-dry-run` と同時指定できない
- `--enable-focus-write` でも実行できるのは `focus.*` 操作のみ。他の操作は拒否する
- loopback ホスト以外・Docker の wildcard bind では承認フローを有効化できない
- 既定は読み取り専用で、GET/HEAD のみ。`/write` 配下の POST はログイン・CSRF・Origin 検証を通る

## 3. 画面と操作

| 画面 | 内容 |
|---|---|
| `/focus` | 現在の集中状態、今日の集中時間、実集中時間、目標、7日分析、提案、セッション履歴（読み取り専用） |
| `/write/focus` | ログイン後、開始・一時停止・再開・終了、科目/目標/既定集中時間の設定フォーム |
| `/write/operations/<id>` | プレビュー確認、承認、実行、監査履歴 |

操作種別:

- `focus.goal.set`: 日次/週次目標、科目、既定セッション時間、説明
- `focus.session.start`: 科目・トピック、集中時間（分）
- `focus.session.pause`: 一時停止（休憩開始を記録）
- `focus.session.resume`: 再開（休憩終了までの復帰時間を記録）
- `focus.session.end`: 終了（実時間省略時は休憩を除いた経過時間、`abandon` で中断終了）

## 4. データと安全性

- `focus.db` はスキーマ v2。`focus_breaks` に一時停止区間を保存し、`focus_sessions.paused_at` で一時停止状態を管理する
- 休憩時間は実集中時間から除外する
- `/focus` の読み取りは `mode=ro` + `query_only=ON` で、DB が無い場合は作成しない
- 個人データはローカルのみ。外部送信・LLM・アプリ強制制限は行わない
- 既存データの削除は行わない（セッション・目標は追記のみ）
- 認証方式の変更・外部公開はこの機能に含めない

## 5. 制限

- 一時停止・再開は GUI/CLI から行う手動操作で、OS のスリープやアプリ切り替えを自動検知しない
- Phase 2 の Adaptive Focus は `/focus` に分析と提案理由を表示し、適用は `/write/focus` の `focus.adaptive.apply` 承認フロー経由（`docs/focus_adaptive.md`）
- Phase 3 の Focus Experiment は `/focus` に比較結果と注意書きを表示し、作成・記録は `/write/focus` の `focus.experiment.*` 承認フロー経由（`docs/focus_experiment.md`）
- 複数端末・PWA 対応は別 Issue（Phase 5）
- 実書き込みの有効化前にバックアップを取得する場合は `data/focus.db` を手動コピーする
