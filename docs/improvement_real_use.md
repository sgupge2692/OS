# Personal Improvement System 実利用ガイドと7日間検証計画

最終更新: 2026-12-18

## 1. 目的と前提

このガイドは、実際の学習・集中記録を使って Personal Improvement System を今日から試し、7日後に次に進むか判断するための手順をまとめる。

- 根拠にするのは、このリポジトリの `data/` に実際に記録された値だけとする。テスト用DBや架空の記録を実利用の検証に使わない。
- 記録がない期間は「データ不足」として扱い、推測で補完しない。提案が出ないこと自体も正しい結果である。
- 改善提案は仮説であり、因果関係を証明しない。7日間の集計や短い実験で「効果があった」と断定しない。
- データはローカルのみ。外部への送信・LLMによる生成・自動制限は行わない。

### 現在のデータ状態を確認する

```bash
.venv/bin/python -m ryotaos gui --check
.venv/bin/python -m ryotaos insights --days 14
.venv/bin/python -m ryotaos behavior --days 14
```

ドメインDBがまだない場合、`insights` / `behavior` は `unavailable` や「データ不足」を表示する。これは正常な状態であり、空のDBを手動で作る必要はない。最初の実記録コマンドが対象DBを作成する。

## 2. 記録を始める

### 2.1 集中セッションを記録する

CLIで、実際に勉強を開始した時点で開始し、実際の終了・中断を記録する。

```bash
.venv/bin/python -m ryotaos focus session start --topic "OS" --goal-minutes 45

# 実際に中断したときだけ
.venv/bin/python -m ryotaos focus session interrupt --reason "通知" --category notification

# 実際に終了したとき
.venv/bin/python -m ryotaos focus session end

# 終了後に振り返りを1回
.venv/bin/python -m ryotaos focus session reflect --note "途中で通知を確認した。次はスマホを遠ざける。" --rating 3
```

- 迷った時間や過去の記憶を後から埋めない。記録できなかった場合は空欄のままにする。
- `--category` は実際の中断理由に合わせる。例: `internal`（自分の中の雑念）、`external`（人・環境）、`notification`（通知）、`other`。
- `focus session list` で進行中・終了済みのセッションを確認できる。

### 2.2 学習ログを記録する

ページ数や教材を追う場合は、実際に学習した内容を記録する。

```bash
.venv/bin/python -m ryotaos study log OS --minutes 45 --material "OSの教科書" --start-page 10 --end-page 20 --notes "プロセスとスレッド"
```

- 集中セッションは集中・中断の記録、`study log` は学習時間・ページ・教材の記録として別々に使う。
- 同じ時間を二重に数えないよう、実際に測った学習だけを記録する。
- 学習計画の達成率も見たい場合は、先に実在する計画を作る。

```bash
.venv/bin/python -m ryotaos study plan create OS --start-page 10 --end-page 200 --exam 2027-01-31 --material "OSの教科書" --daily-minutes 60
```

### 2.3 GUIでFocusを記録する場合

CLIの代わりにGUIで集中を記録することもできる。

```bash
.venv/bin/python -m ryotaos gui --enable-focus-write
```

`http://127.0.0.1:8765/write/login` でログインし、認証トークンは `data/gui_auth_token` を確認する。`/write/focus` の開始・一時停止・再開・終了は、毎回プレビュー → 承認 → 実行を経由する。

注意: `--enable-focus-write` と `--enable-improvement-write` は同時に指定できない。改善提案の承認に切り替えるときはGUIを停止して起動し直す。最初はCLIで記録し、承認時だけ改善提案書き込みモードのGUIを起動する運用が簡単である。

## 3. 7日間の実利用検証計画

7日間は「効果を証明する期間」ではなく、**実データが集まるか、システムが実生活で使えるかを確認する期間**とする。

| 日 | 実際に行うこと | 判断・注意 |
|---|---|---|
| Day 0（今日） | 上の確認コマンドを実行し、必要なら `focus goal set --daily-minutes 60 --weekly-minutes 300 --subject OS --default-session-minutes 45` と実在する学習計画を作る | 既存DBがないことを異常扱いしない。バックアップが必要なら `data/` の既存DBをコピーする |
| Day 1〜2 | 実際に勉強した分だけ `focus session start/end`、必要なら `study log` を記録する。1日1回は `focus session reflect` を書く | 記録を増やすために架空のセッションを作らない。記録できなかった日はそのままにする |
| Day 3 | `.venv/bin/python -m ryotaos insights --days 7` と `.venv/bin/python -m ryotaos behavior --days 7` を確認する | `unavailable` / `insufficient` が残るときは、不足しているドメインと理由を確認して記録を続ける。まだ改善提案を無理に作らない |
| Day 4〜6 | 同じように実記録を続ける。集中セッションが3件以上集まったら、`.venv/bin/python -m ryotaos improvement generate --days 7` を一度実行して提案を確認する | 提案の根拠が実測値と対応しているか読む。提案が0件で `insufficient_data` なら、そのまま記録を続ける |
| Day 7 | `.venv/bin/python -m ryotaos insights --days 7`、`behavior --days 7`、`improvement generate --days 7`、`improvement list --status PROPOSED` を実行する | 提案を採用するか拒否するか、または「まだ判断しない」を選ぶ。7日分だけでは効果を断定しない |

### Day 7の判断基準

1. **データ不足が残る場合**: 提案を採用せず、不足している記録（集中・学習・計画など）を確認して、必要ならもう1週間記録する。
2. **提案がある場合**: 根拠・対象指標・基準値・変更案を読み、生活で実行可能かと安全かを確認する。採用は「試す」という意味であり、効果の証明ではない。
3. **提案を採用した場合**: 実験は開始前と同じ長さの期間と、両期間それぞれ3件以上のサンプルが必要である。7日間の実験なら開始前7日分の記録が別に必要になるため、Day 7時点で結果を断定せず、実験期間を設定してから評価する。
4. **計画調整案がある場合**: 評価済みで期待方向と一致した実験結果があり、既存の有効な学習計画があるときだけ生成・適用の対象になる。適用も承認フロー経由でのみ行う。

## 4. 改善提案を承認・実行する

### 4.1 CLIで操作案だけを確認する

CLIの `agent propose` は操作案を表示するだけで、`improvement.db` を変更しない。表示された `kind` と `payload` を確認する。

```bash
.venv/bin/python -m ryotaos agent propose "改善提案 <proposal_id> を採用して"
.venv/bin/python -m ryotaos agent propose "改善提案 <proposal_id> の実験を開始 14日間"
.venv/bin/python -m ryotaos agent propose "実験 <experiment_id> を終了して"
.venv/bin/python -m ryotaos agent propose "実験 <experiment_id> を評価して"
.venv/bin/python -m ryotaos agent propose "計画調整案 <adjustment_id> を適用して"
```

CLIには直接書き込む承認コマンドはない。実際の採用・拒否・実験・評価・計画調整は次のGUI承認フローで行う。

### 4.2 GUI承認フロー（実際の書き込み）

```bash
.venv/bin/python -m ryotaos gui --enable-improvement-write
```

1. ブラウザで `http://127.0.0.1:8765/write/login` を開く。
2. このマシンで `data/gui_auth_token` の内容を確認して入力する。トークンは他人に見せない。
3. ログイン後、`Approval Center` に実際のモードが表示されることを確認する。改善提案書き込みモードでは「改善提案書き込みモード」と表示される。
4. `/write/agent` に同じ自然言語指示を入力するか、`/write/new` で `kind` と `payload` を入力してプレビューを作る。
5. プレビュー画面で、操作種別・リスク・対象のタイトル・根拠・警告を確認する。改善操作では対象の提案タイトルや根拠、実験期間、計画の変更前後が表示される。
6. 操作詳細画面で「承認」を押し、内容を再確認して「実行」を押す。実行時だけ `improvement.db` が更新される。
7. `/write/history` と `/write/audit` で実行結果と監査ログを確認する。

注意:

- `--enable-improvement-write` は loopback 起動でのみ有効で、Focus操作は書き込めない。Focus書き込みが必要なら `--enable-focus-write` で起動し直す。
- Dry-runの確認は `gui --enable-dry-run` で行う。Dry-runでは承認・実行してもドメインDBは変わらないため、実利用の採用・実験には使わない。
- 同じ操作を二重に実行しても、承認トークンの消費と状態検証で拒否される。
- 操作詳細の「Undo」は設計確認用であり、実際の取り消しは行わない。誤操作を避けるため、プレビューの対象内容を確認してから承認する。

### 4.3 実験と計画調整の確認

```bash
.venv/bin/python -m ryotaos improvement experiments
.venv/bin/python -m ryotaos improvement experiment-show <experiment_id>
.venv/bin/python -m ryotaos improvement plan-adjustments
.venv/bin/python -m ryotaos improvement plan-adjustment-show <adjustment_id>
```

- 実験の結果が `consistent_with_expectation` でも因果関係の証明ではない。`causality_claimed: false` と交絡要因の注意を確認する。
- 実験は開始前と実験中それぞれ3件以上のサンプルがないと `effect: unknown` になる。サンプル不足を無視して効果を主張しない。
- 計画調整案は、評価済み実験の結果が期待方向と一致し、有効な計画がある場合だけ生成される。適用すると既存の `replan` で新しい計画リビジョンが作られ、旧計画は `superseded` になる。

## 5. 今日から使う最短チェックリスト

- [ ] `gui --check`、`insights`、`behavior` で現在のデータ不足を確認した。
- [ ] `focus goal set` と、必要なら実在する `study plan create` を実行した。
- [ ] 実際の勉強を `focus session` と `study log` に記録した（架空のデータは入れていない）。
- [ ] Day 3とDay 7に `insights` / `behavior` を確認した。
- [ ] 提案が出た場合、根拠を読んでから `gui --enable-improvement-write` で承認・実行した。
- [ ] 7日間で効果を断定せず、次に記録を続けるか、実験を開始するかを決めた。
