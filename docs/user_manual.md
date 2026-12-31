# RyotaOS ユーザーマニュアル

最終更新: 2026-12-26

対象バージョン: `ryotaos 0.1.0`（`main` のコミット `ec20c84` 時点）

対象読者: プログラミングの知識がなく、ブラウザとターミナルの基本操作で RyotaOS を使いたい人。

関連 Issue: [#274 一般ユーザー向け日本語操作マニュアルを作成する](https://github.com/sgupge2692/OS/issues/274)

> 本書は、このリポジトリに実装済みの機能だけを説明します。将来の機能や未確認の不具合原因を推測して書くことはしません。画面上の表現やコマンドは、実際のアプリで確認したものです。

## 目次

- [1. はじめに・安全上の注意](#sec1)
- [2. セットアップ・起動](#sec2)
- [3. ダッシュボード](#sec3)
- [4. アシスタントと今日のまとめ](#sec4)
- [5. 学習](#sec5)
- [6. 試験問題](#sec6)
- [7. Focus（集中）](#sec7)
- [8. フィットネス](#sec8)
- [9. 就活](#sec9)
- [10. 知識](#sec10)
- [11. 計画](#sec11)
- [12. 改善・行動分析（Personal Insights / Improvement）](#sec12)
- [13. 大学・講義データ整理](#sec13)
- [14. アプリ生成](#sec14)
- [15. Agent Control Center とマルチエージェント](#sec15)
- [16. 通知](#sec16)
- [17. 承認付き書き込み（Approval-first Write）](#sec17)
- [18. Dry-run・一括承認・監査・実行履歴](#sec18)
- [19. iPhone PWA と接続の注意](#sec19)
- [20. データとバックアップ・トラブルシューティング](#sec20)

## 本書の表記

- 画面名は、GUI 上部のナビゲーションに表示される名前です（例: 「学習」「集中」「Agent」）。
- URL は `http://127.0.0.1:8765` を既定とします。ポートを変えた場合は読み替えてください。
- コマンドはリポジトリのフォルダで実行します。仮想環境の Python を `.venv/bin/python` と書きます。ターミナルを開き直した場合は、先に `source .venv/bin/activate` を実行していれば `python` と読み替えられます。
- 「CLI」はターミナルから実行する任意の方法です。GUI だけで使いたい人は、各章の GUI 手順だけ読めば使えます。
- `<...>` は、実際の ID・日付・フレーズに置き換える部分です。
- 「押す」「選ぶ」はブラウザ上の操作です。書き込みフローでは **プレビュー → 承認 → 実行** の順番を省略できません。

<a id="sec1"></a>
## 1. はじめに・安全上の注意

### RyotaOS でできること

RyotaOS は、学習・集中・筋トレ・就活・知識・計画・大学の講義データを、手元のパソコンだけで管理するためのツールです。

- ブラウザでデータを確認できます（読み取り専用 GUI）。
- 必要なデータは、承認フロー付きの書き込み機能から追加できます。
- 学習計画、試験問題、通知候補、改善提案、講義動画の処理などを補助します。
- データは Mac の中に保存され、クラウドや外部サービスへ自動送信されません。
- ローカル LLM を使う機能は、手元の Ollama にだけ接続します。

### まず覚える6つのルール

1. **最初は読み取り専用です。** 何も指定せず起動した GUI は、データを変更しません。
2. **書き込みには専用の起動フラグが必要です。** フラグなしで書き込みができることはありません。
3. **書き込みは「プレビュー → 承認 → 実行」の3段階です。** プレビューや承認だけではデータは変わりません。
4. **外部公開はしません。** GUI は既定で `127.0.0.1`（この Mac だけ）でのみ待ち受けます。インターネットや LAN へ公開する設定は自動で行いません。
5. **バックアップを取ってから書き込みます。** 初めて書き込む前や、まとまった作業の前はデータをコピーしてください。
6. **認証トークン・個人データ・バックアップを共有しません。** スクリーンショットやログを送る場合も、トークンや個人情報を除いてください。

### 起動モードの一覧

書き込み用のフラグは、**同時に1つだけ**指定できます。2つ以上指定すると起動エラーになります。

| モード | 起動フラグ | 変更されるもの | 主な用途 |
|---|---|---|---|
| 読み取り専用 | なし | 何も変更しない | 画面の確認 |
| Dry-run | `--enable-dry-run` | 承認フローの操作記録と監査記録だけ。ドメイン DB は変更しない | 書き込み手順の練習 |
| Focus | `--enable-focus-write` | `focus.db` のみ | 集中セッションと目標 |
| 学習・生活データ | `--enable-domain-write` | `study.db` / `fitness.db` / `career.db` / `knowledge.db` / `focus.db` | 学習・筋トレ・就活・知識・集中 |
| 改善提案 | `--enable-improvement-write` | `improvement.db` のみ | 改善提案の採用・拒否・実験 |
| 自己改善 | `--enable-self-improvement-write` | 自己改善の承認状態。高リスク承認時のみ隔離 worktree 内で実装 | 自己改善提案の承認 |
| 大学ファイル移動 | `--enable-university-write` | 大学データの実ファイル（高リスク承認後の `action=move` のみ） | 講義ファイルの整理 |

### データと秘密情報

- 個人データは `data/`、設定は `config/settings.json`、ログは `logs/` にあります。
- 承認フローのログイン用トークンは `data/gui_auth_token` にあります。これは自分だけが見られるようにしてください。
- 改善提案や承認操作の記録には、入力内容が含まれることがあります。バックアップと同様に個人情報として扱ってください。
- 外部公開用の設定変更、認証の無効化、Host/Origin 検証の回避は行いません。

<a id="sec2"></a>
## 2. セットアップ・起動

### 必要なもの

- macOS（講義動画の自動監視と局所文字起こしは macOS 向け）
- Python 3.11 以上（README の手順では `uv` で Python 3.12 の仮想環境を作る例を示しています）
- ターミナル
- ブラウザ（Safari / Chrome など）

用途に応じて次も使います。

| 用途 | 必要なもの |
|---|---|
| 講義動画の音声化 | `ffmpeg` |
| 文字起こし | `mlx-whisper`（Apple Silicon 向け） |
| Downloads の自動監視 | `fswatch` |
| PDF の知識取り込み | `pdftotext`（`poppler`） |
| Docker で動かす場合 | Docker Desktop / Docker Compose |

### 初回セットアップ

リポジトリのフォルダをターミナルで開き、次を実行します。すでに `.venv` がある場合は仮想環境の作成は不要です。

```bash
brew install uv ffmpeg fswatch
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install mlx-whisper
```

PDF を取り込む場合は `brew install poppler` も実行します。

設定ファイルがまだ無い場合だけ、サンプルからコピーします。既存の `config/settings.json` は上書きしません。

```bash
cp config/settings.example.json config/settings.json
```

`config/settings.json` の主な項目は次のとおりです。

| 項目 | 既定値 | 内容 |
|---|---|---|
| `data_root` | `data` | データの保存先 |
| `university_root` | `data/university` | 大学データの保存先 |
| `downloads_dir` | `~/Downloads` | 講義動画を探すフォルダ |
| `courses_file` | `config/courses.json` | 科目名と判定パターン |
| `database` | `data/jobs.db` | 講義ジョブの DB |
| `log_file` | `logs/ryotaos.log` | アプリのログ |
| `watcher.auto_move` | `false` | Watcher が原本を自動で動かすか |
| `stability` | 10秒×3回、30秒静止 | ダウンロード完了の判定 |
| `llm` | Ollama の接続先とモデル | ローカル LLM の設定 |

パスは環境変数 `RYOTAOS_DATA_ROOT`、`RYOTAOS_UNIVERSITY_ROOT`、`RYOTAOS_DOWNLOADS_DIR`、`RYOTAOS_COURSES_FILE`、`RYOTAOS_DATABASE`、`RYOTAOS_LOG_FILE` でも上書きできます。個人のパスや認証情報は Git にコミットしないでください。

### 動作確認と起動

リポジトリのフォルダで次を実行します。

```bash
.venv/bin/python -m ryotaos --version
.venv/bin/python -m ryotaos gui --check
.venv/bin/python -m ryotaos gui
```

- `--version` は例として `ryotaos 0.1.0` のように表示されます。
- `gui --check` はサーバーを起動せず、設定とデータの読み取りを確認します。
- `gui` を実行したら、ブラウザで `http://127.0.0.1:8765` を開きます。
- ターミナルで `Ctrl+C` を押すとサーバーを停止します。
- ポートが使われている場合は、別のポートを指定します。

```bash
.venv/bin/python -m ryotaos gui --port 8899
```

その場合はブラウザでも `http://127.0.0.1:8899` を開きます。**起動時に表示された URL と同じホスト名・ポートを使ってください。**

### 科目フォルダの初回登録

講義の自動振り分けや試験問題の生成には、科目名とファイル名のパターン登録が必要です。初回だけ実行します。

```bash
.venv/bin/python skills/university/course_generator.py "オペレーティングシステム" --slug operating_system --pattern OS --pattern "オペレーティングシステム"
```

- `config/courses.json` に科目が登録され、`data/university/operating_system/` に標準フォルダが作られます。
- 既存の科目フォルダの中身は消しません。
- `--pattern` に一致しないファイル名は自動判定されません。推測して別科目へ入れることはありません。

### iPhone から使う前の確認（任意）

```bash
.venv/bin/python -m ryotaos gui --readiness
.venv/bin/python -m ryotaos gui --readiness --json
```

`gui --readiness` は、サーバーを起動せずに PWA の資産と安全設定を確認します。すべて OK なら終了コード 0、要確認なら 2 です。詳細は[第19章](#sec19)を参照してください。

<a id="sec3"></a>
## 3. ダッシュボード

### 何ができるか

ナビゲーションの「概要」、または `http://127.0.0.1:8765/` を開くと、今日の状態をまとめて確認できます。

表示される主な項目は次のとおりです。

1. 今日の TODO
2. 学習計画と進捗
3. Study Analytics（学習分析）
4. Fitness 記録
5. Career 選考状況
6. 講義処理ジョブ
7. Watcher 稼働状態
8. RyotaOS バージョン

### GUI 手順

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ブラウザで `http://127.0.0.1:8765/` を開きます。
3. 各カードを確認します。データが無い項目は「まだありません」などと表示されます。

### CLI の例

全体の今日のまとめは、ダッシュボードとは別に「今日」ページや `daily` コマンドでも確認できます。

```bash
.venv/bin/python -m ryotaos daily
.venv/bin/python -m ryotaos daily --json
.venv/bin/python -m ryotaos study status
```

### 注意

- データベースがまだ無い項目があるのは異常ではありません。最初の記録を作ったときに作られます。
- Watcher の状態は macOS の launchd から読み取ります。macOS 以外や Docker では「確認対象外」と表示されます。
- ダッシュボードの表示は、データを変更しません。

<a id="sec4"></a>
## 4. アシスタントと今日のまとめ

### 何ができるか

ナビゲーションの「アシスタント」では、日本語で質問すると、ローカルの既存データを読み取って答えを返します。外部 AI やインターネットには接続しません。

例:

- 「今日のTODO」
- 「学習状況」
- 「筋トレ状況」
- 「就活の期限」
- 「今日のまとめ」
- 「通知」
- 「改善提案」

ナビゲーションの「今日」では、学習・復習・試験・課題・就活を横断し、今日確認することを優先度順に表示します。

### GUI 手順（アシスタント）

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ナビゲーションの「アシスタント」を開きます。
3. 入力欄に質問を入力して送信します。
4. 結果と、必要に応じて「確認事項」を確認します。対象が曖昧な場合は、推測せず質問が返ります。

例として、次のような入力が使えます。

```text
今日のTODO
学習状況
筋トレ状況
就活の期限
今日のまとめ
通知
```

アシスタントの画面は読み取り専用です。ここからデータを書き換えることはありません。

### GUI 手順（今日）

1. ナビゲーションの「今日」を開きます。
2. 次のような項目を確認します。
   - 今日の TODO（期限切れを含む）
   - 今週の TODO
   - 今週の試験
   - 進行中の計画
   - 直近のレビュー
   - 今日の学習・通知候補・改善提案
3. 学習や就活の画面へ移動して詳細を確認します。

### CLI の例

```bash
.venv/bin/python -m ryotaos agent ask "今日のTODO"
.venv/bin/python -m ryotaos agent ask "今日のまとめ"
.venv/bin/python -m ryotaos agent ask "通知"
.venv/bin/python -m ryotaos agent route "今日のTODO"
.venv/bin/python -m ryotaos agent intents
.venv/bin/python -m ryotaos daily --today 2026-12-26
```

- `agent ask` は読み取り操作を実行します。
- `agent route` は実行せず、どの意図・Skill に振り分けるかだけを表示します。
- `agent intents` は対応している入力の一覧を表示します。
- `daily` は横断サマリを表示します。

### 注意

- CLI の `agent ask ... --execute` は、書き込みを直接実行するコマンドです。承認フローのプレビューを経由しません。安全に書き込みたい場合は GUI の承認フローを使ってください。
- アシスタントは日付を「今日」「明日」「12/20」「2026-12-20」などとして扱えます。基準日を固定したい場合は `--today` を使います。
- アシスタントは単一ステップの振り分けです。複数の作業をまとめて自動実行することはありません。
- データが無い項目は「未登録」や「データ不足」と表示されます。もっともらしい値を推測して補うことはありません。

<a id="sec5"></a>
## 5. 学習

### 何ができるか

学習時間、教材、ページ、学習 TODO、試験日、試験日から逆算した学習計画、期間別の学習分析を管理します。データは `data/study.db` に保存されます。

### GUI での確認

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ナビゲーションの「学習」を開きます。
3. 次の項目を確認します。
   - 直近の学習セッション
   - TODO
   - 試験
   - 学習計画

「学習」の画面自体は読み取り専用です。追加・完了・再計画は、承認付き書き込みか CLI で行います。

### GUI での書き込み

学習記録・学習 TODO・学習計画の追加には、書き込みモードで起動します。

```bash
.venv/bin/python -m ryotaos gui --enable-domain-write
```

1. ブラウザで `http://127.0.0.1:8765/write/login` を開きます。
2. この Mac の `data/gui_auth_token` の内容を確認して入力します。

```bash
cat data/gui_auth_token
```

3. ログイン後、`http://127.0.0.1:8765/write/personal` を開きます。
4. 次のフォームから入力します。
   - 学習記録を追加
   - 学習TODOを追加
   - 学習計画を作成
5. 「プレビューする」を押します。
6. 操作詳細で、科目・時間・ページ・期限・警告を確認します。
7. 「承認」を押し、内容をもう一度確認してから「実行」を押します。
8. 結果が `SUCCEEDED` になったことを確認します。

- 学習記録の必須項目は「科目」と「学習時間(分)」です。
- ページを記録する場合は、開始ページと終了ページを両方入力します。
- 学習計画は、科目・開始ページ・終了ページ・試験日が必須です。
- 既存の有効な計画と重複する計画は、実行時に拒否されることがあります。
- 計画の再計画や試験の追加は、現在 GUI の専用フォームではなく CLI で行います。

### CLI の例

```bash
.venv/bin/python -m ryotaos study log operating_system --minutes 45 --material "OSの教科書" --start-page 10 --end-page 20 --notes "プロセスとスレッド"
.venv/bin/python -m ryotaos study status
.venv/bin/python -m ryotaos study status --course operating_system --since 2026-12-01
.venv/bin/python -m ryotaos study task add operating_system "p21-40を読む" --due 2026-12-30 --notes "章末問題も解く"
.venv/bin/python -m ryotaos study task list
.venv/bin/python -m ryotaos study task done <TASK_ID>
.venv/bin/python -m ryotaos study task carry
.venv/bin/python -m ryotaos study exam add operating_system --date 2027-01-20 --title "期末試験" --range "第1回〜第10回"
.venv/bin/python -m ryotaos study exam list --upcoming
.venv/bin/python -m ryotaos study plan create operating_system --material "OSの教科書" --start-page 10 --end-page 200 --exam 2027-01-20 --daily-minutes 60 --difficulty normal
.venv/bin/python -m ryotaos study plan list
.venv/bin/python -m ryotaos study plan show --course operating_system
.venv/bin/python -m ryotaos study plan replan --course operating_system --current-page 80
.venv/bin/python -m ryotaos study plan today --course operating_system
.venv/bin/python -m ryotaos study analytics --days 14
```

- 科目は、登録した科目の slug または科目名を指定します。上の例の `operating_system` は、[第2章](#sec2)の科目登録で作った slug の例です。
- 日付は `YYYY-MM-DD` です。省略時は今日になります。
- `study plan show` は引数なしではエラーになります。`--course` か、`study plan list` で確認した完全な `--plan-id` を指定してください。短縮 ID は使えません。
- `study plan today` は、今日の計画を学習 TODO として登録します。
- `study plan replan` は、現在ページ・日数・時間から未達分を再計算します。旧計画は履歴として残ります。
- 同じ学習記録の重複登録は拒否されます。実際に学習した内容だけを記録してください。

### よくあるエラーと対処

| 表示 | 意味と対処 |
|---|---|
| `study.db はまだありません。` | まだ記録がありません。最初の `study log` または GUI の書き込みで作られます。 |
| `計画が見つかりません` | `study plan list` で計画 ID を確認し、`--course` または完全な `--plan-id` を指定します。 |
| `重複` に関するエラー | 同じ学習記録がすでにあります。二重登録しないでください。 |
| 日付形式のエラー | `YYYY-MM-DD` 形式で指定します。 |

<a id="sec6"></a>
## 6. 試験問題

### 何ができるか

大学のノートと過去問から、出典・解答・解説付きの試験問題をローカルで生成します。外部 AI や外部 API は使いません。生成結果は保存されず、解答履歴も記録されません。

### 使うとき

- 試験前にノートの確認問題を作りたいとき
- 過去問の形式に沿った用語・穴埋め問題を増やしたいとき
- 出典付きで復習したいとき

### 事前に必要なもの

- `data/university/<科目slug>/notes/*.md` のノート、または
- `data/university/<科目slug>/exams/` 配下の過去問ファイル

ノートと過去問は、[第2章](#sec2)の科目登録と、[第13章](#sec13)の講義処理・ノート生成で作れます。科目データが無い場合は、先に科目を登録してノートを作成してください。

### GUI 手順

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ナビゲーションの「試験問題」を開きます。
3. 「科目」から問題を作る科目を選び、「問題を生成」を押します。
4. 表示される問題、解答、解説、出典、弱点候補、警告を確認します。
5. 解答を見るには、各問題の「解答・解説」を開きます。

- この画面は読み取り専用で、生成結果を保存しません。
- 同じ科目を選び直すと再生成できます。
- 出典のない問題は生成されません。
- 弱点候補は、学習記録とノートから読み取り専用で作られます。正答率の記録はありません。

### CLI の例

```bash
.venv/bin/python -m ryotaos exam generate operating_system
.venv/bin/python -m ryotaos exam generate operating_system --limit 10 --json
.venv/bin/python -m ryotaos exam generate operating_system --out questions.md
.venv/bin/python -m ryotaos exam generate operating_system --notes note.md --past-exam past.md
.venv/bin/python -m ryotaos agent ask "「OS」の試験問題を作って"
```

- `--out` を付けた場合だけファイルへ保存します。既存ファイルは `--force` なしで上書きしません。
- 生成物は `exams/generated/` に置かれ、次回の自動探索から除外されます。
- 出力形式はノートの定義・箇条書き・強調語、過去問の `Q:` / `A:` / `解説:` などから作られます。

### 注意

- これは決定論的な生成で、AI による自由作文ではありません。元のノート・過去問に無い内容は作りません。
- 解答履歴を保存しないため、正答率ベースの弱点分析はできません。弱点候補は学習記録と出典タグからの候補です。
- 問題数が少ない・ゼロの場合は、元データの形式や科目 slug を確認してください。

<a id="sec7"></a>
## 7. Focus（集中）

### 何ができるか

集中セッション、学習目標、集中時間の分析、Soft Focus の提案、自己比較実験（Focus Experiment）を管理します。アプリを強制終了したり制限したりはしません。

### GUI での確認

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ナビゲーションの「集中」を開きます。
3. 次の項目を確認します。
   - 現在の集中状態
   - 進行中セッション
   - 学習目標
   - Study 連携
   - Focus Analytics（7日）
   - Adaptive Focus の提案
   - Focus Experiment の比較結果
   - セッション履歴

「集中」の画面は読み取り専用です。

### GUI での書き込み

```bash
.venv/bin/python -m ryotaos gui --enable-focus-write
```

または、`--enable-domain-write` でも Focus 操作を書き込めます（両方は同時に使えません）。

1. `http://127.0.0.1:8765/write/login` でログインします。
2. `http://127.0.0.1:8765/write/focus` を開きます。
3. 次の操作をフォームから選びます。
   - 科目・学習目標・集中時間の設定
   - 集中セッションの開始・一時停止・再開・終了
   - Adaptive Focus の提案適用
   - Focus Experiment の作成・記録
4. 每回「プレビュー → 承認 → 実行」を行います。

- 一時停止・再開は手動操作です。OS のスリープやアプリ切り替えを自動検知しません。
- 休憩時間は実集中時間から除外されます。
- 実時間（分）は終了時に省略できます。省略した場合は、休憩を除いた経過時間が使われます。
- 「中断として終了」を選ぶと、中断として記録されます。

### CLI の例

```bash
.venv/bin/python -m ryotaos focus goal set --daily-minutes 60 --weekly-minutes 300 --subject OS --default-session-minutes 45 --description "試験対策"
.venv/bin/python -m ryotaos focus goal show
.venv/bin/python -m ryotaos focus session start --topic "OS" --goal-minutes 45
.venv/bin/python -m ryotaos focus session pause
.venv/bin/python -m ryotaos focus session resume
.venv/bin/python -m ryotaos focus session interrupt --reason "通知" --category notification
.venv/bin/python -m ryotaos focus session end --minutes 40
.venv/bin/python -m ryotaos focus session reflect --note "途中で通知を確認した。次はスマホを遠ざける。" --rating 4
.venv/bin/python -m ryotaos focus session list --status completed
.venv/bin/python -m ryotaos focus status
.venv/bin/python -m ryotaos focus analyze --days 7
.venv/bin/python -m ryotaos focus suggest --days 7
.venv/bin/python -m ryotaos focus adaptive show --days 7
.venv/bin/python -m ryotaos focus experiment create --name "通知を切る比較" --hypothesis "通知を切ると中断が減る" --variant-a "通知あり" --variant-b "通知なし" --metric interruptions
.venv/bin/python -m ryotaos focus experiment list
.venv/bin/python -m ryotaos focus experiment record --experiment-id <EXPERIMENT_ID> --variant b --minutes 45 --interruptions 1 --progress-pct 70 --focus-rating 4 --fatigue 3 --note "通知を切った"
.venv/bin/python -m ryotaos focus experiment compare <EXPERIMENT_ID>
```

### アプリ使用ログの同意

アプリ使用ログは、明示的に同意した場合だけ記録されます。同意していない状態では、分析してもアプリ利用の項目は「停止中」と表示されます。

```bash
.venv/bin/python -m ryotaos focus consent status
.venv/bin/python -m ryotaos focus consent enable --confirm
.venv/bin/python -m ryotaos focus app log YouTube --minutes 20 --category entertainment
.venv/bin/python -m ryotaos focus app list --days 7
.venv/bin/python -m ryotaos focus consent disable
```

同意を撤回しても、既存のログは削除されません。外部送信・LLM・強制制限は行いません。

### 注意

- 実際に計測していない時間を後から埋めないでください。記録が無い日はそのままにします。
- 中断理由のカテゴリは `internal`（雑念）、`external`（人・環境）、`notification`（通知）、`other` です。
- 自己比較の結果は傾向であり、因果関係を証明しません。サンプルが少ない場合は判断を保留します。
- 詳しい実運用の手順は [docs/focus_system.md](focus_system.md)、[docs/focus_gui.md](focus_gui.md)、[docs/focus_experiment.md](focus_experiment.md) を参照してください。

<a id="sec8"></a>
## 8. フィットネス

### 何ができるか

種目マスタ、筋トレのセット、体重・体脂肪率、睡眠・疲労、期間分析、漸進的負荷の目安を管理します。データは `data/fitness.db` に保存されます。

### GUI での確認

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ナビゲーションの「フィットネス」を開きます。
3. 次の項目を確認します。
   - 直近28日の分析
   - 推定1RMの最高記録
   - 直近のセット
   - 身体測定
   - 体調
   - 種目

画面は読み取り専用です。

### GUI での書き込み

```bash
.venv/bin/python -m ryotaos gui --enable-domain-write
```

1. `http://127.0.0.1:8765/write/login` でログインします。
2. `http://127.0.0.1:8765/write/personal` を開きます。
3. 次のフォームを使います。
   - 筋トレ種目を登録
   - 筋トレセットを記録
4. 「プレビューする」を押し、内容を確認してから「承認」→「実行」を行います。

- セットを記録する前に、種目を登録しておきます。
- 重量は kg で入力します。自重種目などは重量を空欄にできます。
- RPE は 1〜10 の任意項目です。
- 区分は `push` / `pull` / `legs` / `upper` / `lower` / `full` / `cardio` / `other` などから選びます。空欄にすると直近のセッションを引き継ぎます。
- **体重・体脂肪率と体調（睡眠・疲労）は、現在 GUI の専用フォームではなく CLI で記録します。**

### CLI の例

```bash
.venv/bin/python -m ryotaos fitness exercise add ベンチプレス --muscle-group 胸 --unit kg
.venv/bin/python -m ryotaos fitness exercise list
.venv/bin/python -m ryotaos fitness log ベンチプレス --weight 60 --reps 8 --rpe 8 --kind upper
.venv/bin/python -m ryotaos fitness log 懸垂 --reps 10 --kind upper
.venv/bin/python -m ryotaos fitness sets --since 2026-12-01
.venv/bin/python -m ryotaos fitness body log --weight 70.5 --fat 18
.venv/bin/python -m ryotaos fitness body list
.venv/bin/python -m ryotaos fitness wellness log --sleep 7.5 --fatigue 4
.venv/bin/python -m ryotaos fitness status --days 7
.venv/bin/python -m ryotaos fitness suggest ベンチプレス
.venv/bin/python -m ryotaos fitness analytics --days 28
```

- 種目の単位は `kg` / `bodyweight` / `machine` / `other` です。
- `fitness suggest` は急に重量を上げる指示ではなく、漸進的負荷の目安を表示します。
- 期間内の記録が無い場合は「この期間のトレーニング記録がありません」などの警告が出ます。データ不足の表示は正常です。

### よくあるエラーと対処

| 表示 | 意味と対処 |
|---|---|
| `種目が見つかりません` | 先に `fitness exercise add` で種目を登録します。 |
| `この期間のトレーニング記録がありません` | 期間内にセット記録がありません。記録するか期間を広げます。 |
| 体重の比較に関する警告 | 体重の記録が2件未満です。比較には2件以上の記録が必要です。 |
| `fitness body log --help` でエラーになる | このコマンドのヘルプ表示には既知の不具合があります。実際の記録コマンドは動きます。`--help` を付けずに実行してください。 |

<a id="sec9"></a>
## 9. 就活

### 何ができるか

企業、応募、選考ステータス、面接、質問・逆質問、就活 TODO、締切、期間集計を管理します。データは `data/career.db` に保存されます。

就活で使う選考ステータスは次のとおりです。

| ステータス | 意味 |
|---|---|
| `INTERESTED` | 興味がある |
| `APPLIED` | 応募した |
| `DOCUMENT_SCREENING` | 書類選考中 |
| `APTITUDE_TEST` | 適性検査・テスト |
| `INTERVIEW` | 面接・選考中 |
| `OFFER` | 内定 |
| `REJECTED` | 不合格・不採用 |
| `WITHDRAWN` | 辞退 |

### GUI での確認

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ナビゲーションの「就活」を開きます。
3. 次の項目を確認します。
   - ES期限
   - 面接（予定）
   - 応募
   - 就活TODO
   - 質問・逆質問
   - 状態履歴
   - 企業

画面は読み取り専用です。

### GUI での書き込み

```bash
.venv/bin/python -m ryotaos gui --enable-domain-write
```

1. `http://127.0.0.1:8765/write/login` でログインします。
2. `http://127.0.0.1:8765/write/personal` を開きます。
3. 「就活TODOを追加」フォームを使います。
4. 「プレビューする」→「承認」→「実行」の順に進みます。

- 現在 GUI の専用フォームで追加できるのは **就活 TODO** だけです。
- 企業・応募・面接・質問の登録やステータス変更は CLI で行います。

### CLI の例

```bash
.venv/bin/python -m ryotaos career company add "サンプル株式会社" --industry IT --location 東京 --website "https://example.example"
.venv/bin/python -m ryotaos career company list
.venv/bin/python -m ryotaos career company show "サンプル株式会社"
.venv/bin/python -m ryotaos career applications add "サンプル株式会社" "バックエンドエンジニア" --status APPLIED --source "説明会" --applied-on 2026-12-20 --es-deadline 2026-12-28
.venv/bin/python -m ryotaos career applications list
.venv/bin/python -m ryotaos career applications status <APPLICATION_ID> INTERVIEW --date 2026-12-26 --note "一次面接へ"
.venv/bin/python -m ryotaos career applications history <APPLICATION_ID>
.venv/bin/python -m ryotaos career interview add <APPLICATION_ID> --scheduled "2027-01-10 14:00" --round "一次" --format オンライン --location "https://example.example/meeting"
.venv/bin/python -m ryotaos career interview list --upcoming
.venv/bin/python -m ryotaos career question add <APPLICATION_ID> "志望動機は？" --kind asked
.venv/bin/python -m ryotaos career question add <APPLICATION_ID> "チームの課題は？" --kind reverse --status open
.venv/bin/python -m ryotaos career task add "ESを添削する" --application <APPLICATION_ID> --due 2026-12-28 --priority high --minutes 60
.venv/bin/python -m ryotaos career task list --due-within 7
.venv/bin/python -m ryotaos career task done <TASK_ID>
.venv/bin/python -m ryotaos career deadlines --days 14
.venv/bin/python -m ryotaos career summary --days 30
```

- `company` / `applications` / `interview` / `question` の ID は、追加や一覧の結果に表示されます。
- 面接日時は `2027-01-10 14:00` や ISO 8601 形式で指定します。
- 質問の種別は `asked`（聞かれた質問）と `reverse`（逆質問）です。
- 期限・面接・応募が無い場合は警告が出ますが、エラーではありません。

### 注意

- 企業名や応募 ID があいまいな場合は、一覧で ID を確認してから指定します。
- ステータスを `OFFER` / `REJECTED` / `WITHDRAWN` にすると終了状態として扱われます。変更履歴は残ります。
- 外部の求人サイトへ自動応募したり、メールを送信したりすることはありません。

<a id="sec10"></a>
## 10. 知識

### 何ができるか

メモ、記事、PDF、書籍などの知識ソースを `data/knowledge.db` に登録し、抽出的要約、タグ、全文検索、出典付き抜粋回答、Obsidian 向け Markdown 書き出しを行います。外部 API やネットワーク取得は使いません。

### GUI での確認

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ナビゲーションの「知識」を開きます。
3. 次の操作ができます。
   - キーワードで検索
   - タグで絞り込み
   - ソースのタイトル・本文・要約・タグを確認
   - タグを選んで関連ソースを表示

画面は読み取り専用です。

### GUI での書き込み

```bash
.venv/bin/python -m ryotaos gui --enable-domain-write
```

1. `http://127.0.0.1:8765/write/login` でログインします。
2. `http://127.0.0.1:8765/write/personal` を開きます。
3. 「知識ソースを追加」フォームにタイトル・本文・種別・URL・タグ・要約を入力します。
4. 「プレビューする」→「承認」→「実行」の順に進みます。

- 本文は必須です。
- 同じ本文がすでに登録されている場合は、実行時に拒否されます。
- ファイルからの取り込み、PDF 取り込み、編集、タグ付け、書き出しは CLI を使います。

### CLI の例

```bash
.venv/bin/python -m ryotaos knowledge add --title "機械学習の基礎" --content "本文" --kind article --tag AI
.venv/bin/python -m ryotaos knowledge add --title "講義メモ" --file notes.md --tag memo
.venv/bin/python -m ryotaos knowledge import ~/Documents/papers --recursive --tag paper
.venv/bin/python -m ryotaos knowledge list --tag AI
.venv/bin/python -m ryotaos knowledge search 機械学習
.venv/bin/python -m ryotaos knowledge search 機械学習 --tag ai --json
.venv/bin/python -m ryotaos knowledge ask "機械学習とは"
.venv/bin/python -m ryotaos knowledge show <SOURCE_ID>
.venv/bin/python -m ryotaos knowledge edit <SOURCE_ID> --title "新しいタイトル" --summary "手動要約"
.venv/bin/python -m ryotaos knowledge tag <SOURCE_ID> --add ai --remove memo
.venv/bin/python -m ryotaos knowledge tags
.venv/bin/python -m ryotaos knowledge stats
.venv/bin/python -m ryotaos knowledge export --out ~/vault/inbox
```

- 種別は `note` / `article` / `pdf` / `book` / `video` / `youtube` / `other` です。
- 取り込み対象は `.md` / `.markdown` / `.txt` / `.pdf` です。PDF には `pdftotext` が必要です。
- 要約はローカルの抽出的要約で、意味を考えて書き直す AI 要約ではありません。外部 API は使いません。
- `knowledge ask` は、登録済みソースの本文・要約から質問語に合う文を抽出し、出典付きで表示します。外部 LLM や埋め込みは使いません。
- 検索・一覧・統計・回答・詳細表示は DB を作成・更新しません。DB が無い場合はエラーになります。最初の `knowledge add` または `import` で DB が作られます。
- Obsidian 書き出しは指定したフォルダに Markdown を作るだけで、Obsidian の同期設定は変更しません。

### よくあるエラーと対処

| 表示 | 意味と対処 |
|---|---|
| `Knowledge DB が見つかりません` | まだ知識ソースがありません。先に `knowledge add` または `import` を実行します。 |
| PDF の取り込みに失敗する | `pdftotext` が入っているか確認します。`brew install poppler` で導入できます。 |
| 同じ本文の登録が拒否される | 本文のハッシュが同じソースが既にあります。二重登録しません。 |
| 検索でヒットしない | 表記ゆれ・短い語・タグ絞り込みを確認します。短い語は LIKE 検索へフォールバックします。 |

<a id="sec11"></a>
## 11. 計画

### 何ができるか

日次・週次の TODO、優先度、見積時間、日ごとの学習可能時間、繰越、日次・週次のレビューを管理します。学習タスクと同じ `data/study.db` を使います。

### GUI での確認

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ナビゲーションの「計画」を開きます。
3. 次の項目を確認します。
   - 今日の TODO（期限切れを含む）
   - 今週の TODO
   - 今週の試験
   - 進行中の計画
   - 直近のレビュー

画面は読み取り専用です。

### GUI での書き込み

計画用の学習 TODO は、承認付き書き込みの「学習TODOを追加」から追加できます。

```bash
.venv/bin/python -m ryotaos gui --enable-domain-write
```

1. `/write/login` でログインします。
2. `/write/personal` を開きます。
3. 「学習TODOを追加」で科目・内容・期限・優先度・見積時間を入力します。
4. 「プレビューする」→「承認」→「実行」を行います。

学習可能時間の設定、繰越、レビューの保存は CLI で行います。

### CLI の例

```bash
.venv/bin/python -m ryotaos planning today
.venv/bin/python -m ryotaos planning week
.venv/bin/python -m ryotaos planning task add operating_system "過去問を解く" --due 2026-12-27 --minutes 60 --priority high
.venv/bin/python -m ryotaos planning capacity set 2026-12-27 --minutes 180 --note "休日"
.venv/bin/python -m ryotaos planning capacity list
.venv/bin/python -m ryotaos planning carry --days 7
.venv/bin/python -m ryotaos planning review daily
.venv/bin/python -m ryotaos planning review weekly
.venv/bin/python -m ryotaos planning review list
```

- `planning today` は計画用の今日の TODO を表示します。全体の横断サマリを見たい場合は `daily` を使います。
- `planning carry` は期限切れの未完了タスクを、1日の上限と総数上限の範囲で後ろへ繰り越します。
- `planning review daily/weekly` は、指定日・指定週のレビュー結果を表示します。既定では履歴に保存されます。保存したくない場合は `--no-save` を付けます。
- 優先度は `high` / `normal` / `low` です。

### 注意

- 自動でタスクを完了扱いにしたり、期限を勝手に変更したりしません。
- 繰越は上限を超えると残りを翌日以降へ回します。上限は `--max-per-day` と `--max-total` で調整できます。
- データが無い日は「予定はありません」と表示されます。

<a id="sec12"></a>
## 12. 改善・行動分析（Personal Insights / Improvement）

### 何ができるか

学習・集中・筋トレ・就活の実測データを横断し、データ不足や改善提案を表示します。行動分析では、時間帯別の集中、アプリ利用、中断、復帰、計画達成率などを読み取り専用で分析します。

- Personal Insights: 実測値だけを根拠にした横断分析と提案
- Behavior Analysis: 行動パターンの詳細分析
- Personal Improvement: 改善提案の生成、採用・拒否、実験、計画調整案
- 自己改善: Agent の失敗パターンから改善案を作り、人間の承認後にだけ進める

データが足りないときは提案を無理に作らず、「データ不足」「効果不明」と表示します。因果関係を断定しません。

### GUI での確認

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ナビゲーションの「改善」を開きます。
3. 次の項目を確認します。
   - ドメイン別の実測値
   - 改善提案
   - 注意
   - 分析の制約

「改善」の画面は読み取り専用です。

### GUI での承認・書き込み（Personal Improvement）

改善提案の採用・拒否、実験の開始・終了・評価、計画調整案の適用・拒否は、承認フロー経由でのみ実行します。

```bash
.venv/bin/python -m ryotaos gui --enable-improvement-write
```

1. `http://127.0.0.1:8765/write/login` でログインします。
2. `/write/agent` を開き、日本語で指示を入力します。例えば次のように書きます。

```text
改善提案 <proposal_id> を採用して
改善提案 <proposal_id> を拒否して
計画調整案 <adjustment_id> を適用して
```

3. 「操作案を作成」を押します。
4. 確認事項・注意・構造化入力を読み、「内容を確認しました」を付けて「プレビューへ」を押します。
5. 操作詳細で対象・根拠・警告を確認し、「承認」→「実行」を行います。

- 操作案を作成した時点では、`improvement.db` は変更されません。
- 対象 ID が不明・複数候補・状態が不正な場合は、推測せず確認が返ります。
- `--enable-improvement-write` では `improvement.db` だけが変更されます。Focus の書き込みはできません。
- 提案の詳細確認は CLI の `improvement show <proposal_id>` が便利です。

### CLI の例（分析・提案の確認）

```bash
.venv/bin/python -m ryotaos insights --days 14
.venv/bin/python -m ryotaos behavior --days 14
.venv/bin/python -m ryotaos improvement generate --days 14
.venv/bin/python -m ryotaos improvement list --status PROPOSED
.venv/bin/python -m ryotaos improvement show <PROPOSAL_ID>
.venv/bin/python -m ryotaos improvement experiments
.venv/bin/python -m ryotaos improvement experiment-show <EXPERIMENT_ID>
.venv/bin/python -m ryotaos improvement plan-adjustments
.venv/bin/python -m ryotaos improvement plan-adjustment-show <ADJUSTMENT_ID>
.venv/bin/python -m ryotaos agent ask "改善提案"
.venv/bin/python -m ryotaos agent propose "改善提案 <PROPOSAL_ID> を採用して"
```

- `improvement generate` は提案を生成して `improvement.db` に保存します。これは提案の作成であり、生活ルールの変更ではありません。
- 採用・拒否・実験・計画調整の実行は CLI に直接書き込むコマンドがありません。GUI の承認フローを使います。
- `agent propose` は操作案を表示するだけで、DB を変更しません。

### 注意

- 7日間などの短い期間では効果を断定できません。実験は開始前と実施中の両方に3件以上のサンプルが必要で、足りない場合は「効果不明」になります。
- 提案は仮説です。根拠の数値と交絡要因を確認してから採用してください。
- 詳しい実運用の手順は [docs/improvement_real_use.md](improvement_real_use.md) と [docs/improvement_loop.md](improvement_loop.md) を参照してください。
- 行動分析の詳細は [docs/behavior_analysis.md](behavior_analysis.md)、横断分析は [docs/personal_insights.md](personal_insights.md) を参照してください。

<a id="sec13"></a>
## 13. 大学・講義データ整理

### 何ができるか

大学の講義動画・音声・文字起こし・ノート・過去問・Anki 候補を扱います。また、大学データのファイル名・重複・移動計画を読み取り専用で確認し、高リスク承認後にだけ安全な移動を実行できます。

この章は3つに分かれます。

1. 講義動画の処理（音声化・文字起こし・ジョブ管理・Watcher）
2. 要約・ノート・Anki 候補の生成
3. 大学ファイルの整理計画と承認付き移動

### 13.1 講義動画を処理する

個別の動画は `lecture process` で処理します。科目判定 → 音声化 → 文字起こし → 原本の移動を行います。ジョブは `data/jobs.db` に記録されます。

```bash
.venv/bin/python -m ryotaos lecture process ~/Downloads/Tp9-2026-3.mp4 --dry-run
.venv/bin/python -m ryotaos lecture process ~/Downloads/Tp9-2026-3.mp4
.venv/bin/python -m ryotaos lecture process ~/Downloads/Tp9-2026-3.mp4 --course operating_system
.venv/bin/python -m ryotaos lecture process ~/Downloads/Tp9-2026-3.mp4 --no-move
.venv/bin/python -m ryotaos lecture process ~/Downloads/Tp9-2026-3.mp4 --force
.venv/bin/python -m ryotaos lecture batch ~/Downloads --pattern 'Tp9*.mp4'
.venv/bin/python -m ryotaos jobs list
.venv/bin/python -m ryotaos jobs retry <JOB_ID>
```

- `--dry-run` は判定と予定パスだけを表示し、変換・移動しません。初めての動画はまず `--dry-run` がおすすめです。
- 音声化と文字起こしの両方が成功したときだけ、元の動画を `lectures/` へ移動します。`--no-move` を付けると元動画を移動しません。
- 科目を判定できない・複数候補に一致する動画は、元動画を動かさず `NEEDS_REVIEW` として記録します。
- 既存の出力は `--force` なしで上書きしません。同じ動画は再実行でスキップされることがあります。
- `--force` は既存の音声・文字起こしを作り直します。必要な場合だけ使ってください。
- 失敗時は元の動画が元の場所に残ります。

#### Downloads の自動監視

Downloads に置かれた講義動画を自動で処理できます。

```bash
.venv/bin/python -m ryotaos watcher run --once --dry-run
.venv/bin/python -m ryotaos watcher run --once
.venv/bin/python -m ryotaos watcher run
./services/downloads_watcher/service.sh install
./services/downloads_watcher/service.sh status
./services/downloads_watcher/service.sh logs
./services/downloads_watcher/service.sh uninstall
```

- 既定の完了判定は、10秒間隔で3回連続してサイズと更新時刻が同じで、かつ30秒以上更新が無いことです。
- `watcher.auto_move` は既定で `false` です。Watcher は自動では原本を移動しません（`lectures/` への移動も含めて自動化しない設定です）。原本を残したい場合や、移動を承認制にしたい場合はこのままにしてください。
- 監視開始前に置かれていた動画も処理します。1件失敗しても監視は続きます。
- `Operation not permitted` が出る場合は、macOS の「フルディスクアクセス」に `/bin/bash` を追加します。
- macOS 以外では launchd による常駐管理は使えません。手動で `watcher run` を使います。

### 13.2 要約・ノート・Anki 候補

ローカルの文字起こしから要約・ノート・Anki 候補を作ります。外部 API は使いません。

```bash
.venv/bin/python skills/university/summarize.py data/university/operating_system/transcripts/lecture.txt
.venv/bin/python skills/university/note_generator.py data/university/operating_system/transcripts/lecture.txt
.venv/bin/python -m skills.university.anki_generator data/university/operating_system/notes/lecture.md --style both
```

- 要約は `notes/<名前>.summary.md` と `.summary.json` に出力されます。
- ノートは `notes/<名前>.md` に出力されます。要約が無くても抜粋と全文で作れます。
- Anki 候補は TSV で出力されます。Anki への自動書き込みは行いません。
- 既存ファイルは `--force` なしで上書きしません。
- 文字起こし・要約は変更しません。

### 13.3 大学ファイルの整理計画と承認付き移動

大学データのファイル名統一・重複検査・移動計画を、実ファイルを変更せずに確認できます。

#### GUI での確認

1. 読み取り専用で GUI を起動します。
2. ナビゲーションの「大学整理」を開きます。
3. 移動計画、要確認項目、重複スキップを確認します。

`/university` は読み取り専用で、POST は受け付けません。保存済みの計画が無い場合は、その場で読み取り専用スキャンを行います。

#### CLI での確認

```bash
.venv/bin/python -m ryotaos university plan
.venv/bin/python -m ryotaos university scan
.venv/bin/python -m ryotaos university scan --json
.venv/bin/python -m ryotaos university move
```

- `university plan` は移動計画を表示するだけで、ファイルを変更しません。
- `university scan` は `data/university_organization/` に `manifest.json`、`duplicates.json`、`plan.json` を保存します。
- `university move` は移動プレビューで、実ファイルを変更しません。
- 重複ファイルは削除せず、`skip_duplicate` として報告します。
- 科目・講義回・Part・年度・資料種類が不足・不明な場合は、推測せず `review` になります。
- 移動先に同名ファイルがある場合は上書きせず `review` になります。
- シンボリックリンクは追跡せず、隠しファイルとネストした Git リポジトリは除外します。

#### 承認付きで実際に移動する

実際のファイル移動は高リスク操作です。通常の承認より強い確認が必要です。

```bash
.venv/bin/python -m ryotaos university move-request
.venv/bin/python -m ryotaos university move-approve <OPERATION_ID> --confirm-phrase <PHRASE> --reauth --confirm
```

または、GUI の書き込みモードを使います。

```bash
.venv/bin/python -m ryotaos gui --enable-university-write
```

1. `/write/login` でログインします。
2. `/write/university` を開きます。
3. 移動候補を確認し、「高リスク承認依頼を作成」を押します。
4. 画面に一度だけ表示される確認フレーズを控えます。
5. 「承認画面へ進む」を押し、確認フレーズを入力して「再認証済み」にチェックします。
6. 「承認」→「実行」の順に進みます。

- **依頼作成の時点では実ファイルは変更されません。** 承認して実行したときだけ移動します。
- 実行対象は `action=move` のファイルだけです。`review` と `skip_duplicate` は実行しません。
- 上書きは行いません。途中で失敗した場合は、移動済みのファイルを元へ戻し、結果を `move_journal.jsonl` に記録します。
- 実行前に計画指紋と各ファイルの SHA-256 を再検証します。計画が変わっていた場合は失敗します。
- 成功後は manifest / duplicates / plan を再生成します。
- 確認フレーズ・再認証・一回限りの承認トークンを省略する方法はありません。

### よくあるエラーと対処

| 表示 | 意味と対処 |
|---|---|
| `NEEDS_REVIEW` | 科目を一意に判定できない、または必要な情報が不足しています。`config/courses.json` とファイル名を確認します。 |
| 科目が見つからない | [第2章](#sec2)の `course_generator.py` で科目とパターンを登録します。 |
| 音声化・文字起こしに失敗する | `ffmpeg`、`mlx-whisper`、空の文字起こし結果などを確認します。元動画は移動されません。 |
| `review` が多い | ファイル名に講義回・Part・年度の情報が足りない可能性があります。推測で埋めず、リネーム元を確認します。 |
| 移動承認で失敗する | 計画指紋やファイル内容が変わっています。`university scan` で再確認し、新しい依頼を作ります。 |

詳しい仕様は [docs/university_organization.md](university_organization.md) を参照してください。

<a id="sec14"></a>
## 14. アプリ生成

### 何ができるか

ブラウザの「アプリ生成」画面（`/builder`）で、自然言語の要件から **TODO タスク管理アプリ** または **筋トレ管理アプリ** を生成できます。生成物は `data/workspace/` 配下の専用ワークスペースに保存されます。

生成できるのは、次の2種類のテンプレートだけです。

- TODO / タスク管理アプリ
- 筋トレ / fitness / workout 管理アプリ

自由な Web サイトや、その他の種類のアプリは生成できません。仕様にこれらのキーワードが含まれない場合はエラーになります。

### GUI 手順

1. 読み取り専用で GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui
```

2. ナビゲーションの「アプリ生成」を開きます。
3. 次の項目を入力します。
   - 自然言語のアプリ要件（必須、最大2000文字）
   - タイトル（任意、最大80文字）
   - 専用ワークスペース名（任意、最大80文字）
4. 生成を実行します。
5. 結果画面で、サマリ、画面構成、生成ファイル、テスト結果、auto-fix 履歴、起動状態、エラーを確認します。

例として、要件に次のように入力します。

```text
タスクを追加・完了・削除できる TODO 管理アプリを作りたい
```

または

```text
種目・重量・回数・日付を記録し、履歴と成長グラフを見られる筋トレ管理アプリを作りたい
```

### 注意

- `/builder` の生成は、承認フロー（`/write`）ではなく直接生成です。ただし書き込み先は `data/workspace/` に限定され、既存ファイルは上書きしません。
- GUI で既存のワークスペース名を指定するとエラーになります。GUI に上書きの手段はありません。CLI の `code webapp` には `--force` がありますが、ワークスペース内の既存ファイルを上書きするため、必要な場合だけ使ってください。
- ワークスペース名を空欄にすると、日時から自動で一意の名前を作ります。
- GUI の生成画面では、テスト・auto-fix・サーバー起動は行いません。テスト結果は「未実行」、起動状態は「未起動」と表示されます。未実行の値を成功として扱いません。
- 実テスト・起動確認は CLI の `code e2e` などで別途行います。
- commit / push / PR / 外部公開は行いません。
- 生成物の起動方法は、生成されたワークスペースの README を確認します。

### CLI の例

```bash
.venv/bin/python -m ryotaos code webapp --spec "TODO管理アプリ。タスクを追加・完了・削除できる。" --workspace todo-app --title "My TODO"
.venv/bin/python -m ryotaos code webapp --spec "筋トレ管理アプリ。種目と重量と回数を記録したい。" --workspace fitness-app --title "My Fitness"
.venv/bin/python -m ryotaos code e2e --task "TODO管理Webアプリを作って" --workspace coding-e2e-todo
```

- `code e2e` はテスト・自動修正・ローカル起動確認などを行う検証用コマンドです。時間がかかる場合があります。
- 詳細は [docs/gui_app_builder.md](gui_app_builder.md)、[docs/web_app_generator.md](web_app_generator.md)、[docs/web_app_generator_e2e.md](web_app_generator_e2e.md) を参照してください。

<a id="sec15"></a>
## 15. Agent Control Center とマルチエージェント

### 何ができるか

ナビゲーションの「Agent」（Agent Control Center、`/control`）では、Agent と講義ジョブの状態を読み取り専用で確認できます。

確認できる主な項目は次のとおりです。

- Agent 状態（Main Agent / Coding Agent / Local Coding Agent / Watcher）
- 実行中のジョブ
- 承認待ち操作
- Agent 実行分析、Skill 呼び出し履歴、Tool Calling 成功率、モデル使用状況
- 実行トレース（Execution Trace）
- 自律開発タスクの状態・レビュー・テスト・承認状態
- Multi-Agent の設計レビュー
- Agent Reliability Dashboard
- エラー分類、実行履歴

### GUI 手順

1. 読み取り専用で GUI を起動します。
2. ナビゲーションの「Agent」を開きます。
3. 各セクションを確認します。
4. Multi-Agent の設計レビューを見る場合は、タスク入力欄に最大500文字で内容を入力して送信します。

`/control` は読み取り専用です。Agent の停止・再開、承認、設定変更はここからは実行しません。承認は `/write` の Approval Center で行います。

### Multi-Agent 設計レビューとは

8つの役職（PM / CTO / Engineer / QA / Security / UI-UX / DevOps / CEO など）の観点から、タスクの設計意見・リスク・懸念・代替案・意見の相違を表示します。

- 通常はローカルで決定論的に動きます。外部 API は使いません。
- `--llm` を付けた場合だけ、手元の Ollama を同じモデルで役職ごとに順番に実行します。
- 同じ実行内の意見を、独立した検証や品質保証として扱いません。
- 高リスクと判定された場合は、実行せず停止してユーザー確認を求めます。
- どの役職も安全ルールや承認を無効化できません。

### CLI の例

```bash
.venv/bin/python -m ryotaos agent control
.venv/bin/python -m ryotaos agent control --json
.venv/bin/python -m ryotaos agent reliability --days 30
.venv/bin/python -m ryotaos agent patterns --days 30
.venv/bin/python -m ryotaos code team --task "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って"
.venv/bin/python -m ryotaos code meeting --task "Todo アプリを作り、pytest テストを追加する" --max-roles 4 --max-time 5
.venv/bin/python -m ryotaos code design --task "FizzBuzz の CLI と pytest テストを作る"
.venv/bin/python -m ryotaos review --diff /tmp/change.diff --test-log /tmp/tests.log
```

### 自己改善提案の承認（GUI）

自己改善提案を確認・採用・拒否する場合は、専用の書き込みモードで起動します。

```bash
.venv/bin/python -m ryotaos gui --enable-self-improvement-write
```

1. `/write/login` でログインします。
2. `/write/self-improve` を開きます。
3. 提案の詳細（問題概要、発生回数、関連 trace_id、推定原因、改善案、リスク、受け入れ条件、想定変更範囲、変更可能パス）を確認します。
4. 「採用」または「拒否」を押します。
5. 通常リスクの採用は、通常のプレビュー → 承認 → 実行で確定します。
6. 高リスクの場合は「高リスク追加承認を依頼」→ 確認フレーズと再認証 → 実行の順に進みます。
7. 承認済みの実装を依頼する場合は「隔離 worktree で実装を依頼」を使います。こちらも高リスクの確認が必要です。

- 拒否した提案を後から採用することはできません。
- 承認前・追加承認前に実装が始まることはありません。
- 実装は隔離された worktree だけで行い、`main` の変更、commit、push、PR 作成、merge は行いません。
- 自己改善の run は `data/self_improvement/runs/` に保存されます。詳細は [docs/self_improvement_approval.md](self_improvement_approval.md) を参照してください。

### 注意

- Agent Control Center の表示は読み取り専用で、存在しない DB やログを作りません。
- 実行トレースには生の Tool 出力・ファイル本文・秘密情報・絶対パスを含めない設計です。
- 自律開発の commit / push / PR / CI / merge は、別途高リスク承認（再認証・確認フレーズ・ワンタイムトークン）が必要です。詳細は [docs/autonomous_development.md](autonomous_development.md) を参照してください。
- 詳しい表示項目は [docs/agent_control_center.md](agent_control_center.md) を参照してください。

<a id="sec16"></a>
## 16. 通知

### 何ができるか

学習・就活の期限、試験、面接などから通知候補を作り、重大度付きで表示します。メールやプッシュ通知の送信、既読状態の保存は行いません。

### GUI での確認

1. 読み取り専用で GUI を起動します。
2. ナビゲーションの「通知」を開きます。
3. 通知候補、重大度、期限、残り日数、理由、推奨アクションを確認します。

重大度の目安は次のとおりです。

| 重大度 | 目安 |
|---|---|
| `critical` | 期限切れ |
| `high` | 当日・3日以内 |
| `medium` | 7日以内 |
| `low` | それ以降 |

- 通知候補が0件の場合は「期限の近い通知候補はありません」と表示されます。
- 外部への通知送信は行いません。画面を開いたときに確認するだけです。
- データベースが無い場合は作成しません。

### CLI の例

```bash
.venv/bin/python -m ryotaos notify
.venv/bin/python -m ryotaos notify --days 7 --limit 20
.venv/bin/python -m ryotaos notify --today 2026-12-26 --json
.venv/bin/python -m ryotaos agent ask "通知"
.venv/bin/python -m ryotaos agent ask "7日以内のアラート"
```

### 承認フローの通知との違い

- ナビゲーションの「通知」（`/notifications`）は、期限・試験・面接などの **Smart Notifications** です。ログイン不要の読み取り専用です。
- 書き込みモード内の `/write/notifications` は、承認待ちや操作に関する **承認フローの通知** です。ログインが必要です。混同しないよう確認してください。

<a id="sec17"></a>
## 17. 承認付き書き込み（Approval-first Write）

### 何ができるか

学習・生活データ、Focus、改善提案、大学ファイル移動などを、誤操作を防ぐフローで書き込みます。すべての書き込みは次の流れを通ります。

```text
入力 → プレビュー → 承認 → 実行 → 結果確認
```

### 起動とログイン

書き込み機能を使うには、書き込み用のフラグを1つだけ付けて GUI を起動します。

```bash
.venv/bin/python -m ryotaos gui --enable-domain-write
```

初回起動時に、ログイン用トークンファイル `data/gui_auth_token` が作られます（自分だけが読める権限）。内容を確認してログインします。

```bash
cat data/gui_auth_token
```

1. ブラウザで `http://127.0.0.1:8765/write/login` を開きます。
2. トークンを入力して「ログイン」を押します。
3. ログイン後は最大30日間、このブラウザでログイン状態を保持します（HttpOnly Cookie、絶対期限あり）。
4. 共有のパソコンでは、使い終わったら画面上の「ログアウト」を押します。ログアウトは `/write/logout` です。

- トークンは他人に見せないでください。スクリーンショットにも写さないでください。
- ログイン試行は短時間に10回までです。失敗が続く場合は5分ほど待ちます。
- 起動時の URL のホスト名・ポートと、ブラウザで開く URL を一致させてください。`127.0.0.1` と `localhost` を混ぜると検証エラーになることがあります。

### モード別に変更できるもの

| 起動フラグ | 変更できるもの |
|---|---|
| `--enable-dry-run` | 操作記録・監査記録のみ。ドメイン DB は変更しない |
| `--enable-focus-write` | `focus.db` のみ |
| `--enable-domain-write` | `study.db` / `fitness.db` / `career.db` / `knowledge.db` / `focus.db` |
| `--enable-improvement-write` | `improvement.db` のみ |
| `--enable-self-improvement-write` | 自己改善 run の承認状態。高リスク承認時は隔離 worktree 内の実装 |
| `--enable-university-write` | 大学ファイル移動（`action=move` のみ、高リスク承認後） |

フラグは同時に指定できません。目的に合うモードで起動し直してください。

### どの画面で何を入力できるか

| 画面 | できること |
|---|---|
| `/write` | 承認待ち操作の一覧 |
| `/write/personal` | 学習記録、学習 TODO、学習計画、筋トレ種目、筋トレセット、就活 TODO、知識ソースを追加 |
| `/write/focus` | 学習目標、集中セッションの開始・一時停止・再開・終了、Adaptive Focus の適用、Focus Experiment の作成・記録 |
| `/write/agent` | 自然言語から操作案を作成（`--enable-improvement-write` の改善操作など） |
| `/write/new` | 操作種別と payload（JSON）を直接入力してプレビュー（上級者向け） |
| `/write/self-improve` | 自己改善提案の一覧・詳細・承認依頼 |
| `/write/university` | 大学ファイル移動の高リスク承認依頼 |
| `/write/dry-run` | 入力検証と影響範囲のシミュレーション。操作記録も DB も作らない |
| `/write/batch` | 条件を満たす操作の一括承認 |
| `/write/audit` | 監査ログのハッシュチェーン確認・再検証 |
| `/write/notifications` | 承認フローの通知一覧 |
| `/write/history` | 実行履歴 |
| `/write/logout` | ログアウト |

### 入力から実行までの具体的な流れ

例として、学習記録を追加します。

1. `--enable-domain-write` で GUI を起動します。
2. `/write/login` でログインします。
3. `/write/personal` を開きます。
4. 「学習記録を追加」に、科目・学習日・学習時間(分)・教材・開始ページ・終了ページ・メモを入力します。
5. 「プレビューする」を押します。
6. 「操作詳細」画面で、操作種別・リスク・status・変更内容（正規化後の入力）・警告を確認します。
7. 「承認」を押します。承認だけではデータは変わりません。
8. 状態が実行待ちになったことを確認し、「実行」を押します。
9. 画面上部に「実行が完了しました。対象 DB に反映済みです。」などと表示され、状態が `SUCCEEDED` になることを確認します。
10. 必要に応じて「学習」画面で反映を確認し、`/write/history` と `/write/audit` で履歴を確認します。

### 自然言語で操作案を作る

1. `/write/agent` を開きます。
2. 指示を入力します。例: `ベンチ80kgを8回3セットやった`
3. 「操作案を作成」を押します。
4. 確認事項・注意・構造化入力（payload）を確認します。
5. 内容を確認しましたにチェックを入れ、「プレビューへ」を押します。
6. 以降は通常のプレビュー → 承認 → 実行です。

- 対象が曖昧・不足している場合は、推測せず確認が表示されます。
- 操作案の作成時点では DB を変更しません。
- 対応していない指示は操作案になりません。

### 操作種別（allowlist）

GUI から実行できる操作は、固定の allowlist に登録されたものだけです。任意の SQL や任意のシェルコマンドは実行できません。

主な操作種別は次のとおりです。

| 分類 | 操作種別 |
|---|---|
| 学習 | `study.session.add`, `study.task.add`, `study.plan.create` |
| フィットネス | `fitness.exercise.add`, `fitness.log_set` |
| 就活 | `career.task.add` |
| 知識 | `knowledge.add_source` |
| Focus | `focus.goal.set`, `focus.session.start`, `focus.session.pause`, `focus.session.resume`, `focus.session.end`, `focus.adaptive.apply`, `focus.experiment.create`, `focus.experiment.record` |
| 改善提案 | `improvement.proposal.accept`, `improvement.proposal.reject`, `improvement.proposal.update`, `improvement.experiment.start`, `improvement.experiment.finish`, `improvement.experiment.evaluate`, `improvement.plan.apply`, `improvement.plan.reject` |
| 自己改善 | `self_improve.accept`, `self_improve.reject`, `self_improve.additional_approve`, `self_improve.fix_execute` |
| 大学整理 | `university.move` |
| 自律開発 | `dev.autonomous.deliver` |

### 状態の意味

| 状態 | 意味 |
|---|---|
| `DRAFT` | 下書き（まだプレビュー前） |
| `PREVIEWED` | プレビュー済み・承認待ち |
| `PREVIEW_STALE` | 対象データが変わったため再プレビューが必要 |
| `APPROVED` | 承認済み・実行待ち |
| `EXECUTING` | 実行中 |
| `EXECUTION_UNKNOWN` | 実行結果が確定していない |
| `SUCCEEDED` | 成功 |
| `FAILED` | 失敗 |
| `CANCELLED` | キャンセル |
| `EXPIRED` | 期限切れ |

### 有効期限と再検証

- プレビューの有効期限は約30分です。
- 承認から実行までの有効期限は約10分です。
- 期限を過ぎた操作は `EXPIRED` になり、実行できません。新しい操作を作ります。
- プレビュー後に元のデータが変わった場合、画面に「対象データが変更されました。再プレビューが必要です。」と表示されます。再プレビューしてください。
- 承認トークンは一度だけ使えます。同じ操作を二重に実行することはできません。
- 実行に失敗した場合は、エラー内容を確認してください。データが変更されていないとは限らないため、結果画面と元データを確認します。
- `EXECUTION_UNKNOWN` の場合は自動で再実行せず、状態と履歴を確認してからユーザーが判断します。

### 高リスク操作

`university.move`、`self_improve.additional_approve`、`self_improve.fix_execute`、`dev.autonomous.deliver` などは高リスクです。次の追加確認が必要です。

- 一度だけ表示される確認フレーズの入力
- 「再認証済み」のチェック

確認フレーズ・再認証・一回限りの承認トークンを省略する方法はありません。画面に表示された確認フレーズを正しく入力してください。

### セキュリティ検証とエラー

書き込みの POST は、Host、Origin、Fetch Metadata、Content-Type、CSRF、本文サイズを検証します。代表的なエラー識別子は次のとおりです。

| 識別子 | 意味 |
|---|---|
| `invalid_host` | Host ヘッダーが loopback として不正、または起動時のポートと不一致 |
| `invalid_origin` | Origin が許可されたものと一致しない。原因未確定の環境依存あり |
| `invalid_fetch_site` | クロスサイトからの POST と判定された |
| `invalid_content_type` | フォームの Content-Type が許可されていない |
| `body_too_large` | リクエスト本文が大きすぎる |
| `invalid_csrf` | CSRF トークンが一致しない |

これらはセキュリティのための検証です。無効化する設定や起動フラグはありません。ブラウザを再読み込みしても直らない場合は、[第20章](#sec20)の対処を確認してください。

<a id="sec18"></a>
## 18. Dry-run・一括承認・監査・実行履歴

### Dry-run Simulator（`/write/dry-run`）

入力内容の検証・変更内容・影響範囲・リスクだけを確認できます。操作レコードもドメイン DB も変更しません。

1. いずれかの書き込みモードで GUI を起動し、`/write/login` でログインします。
2. `/write/dry-run` を開きます。
3. 操作種別（例: `study.session.add`）と payload（JSON）を入力します。
4. 「検証」を押します。
5. 検証済み入力、変更内容、影響範囲を確認します。

これは「Dry-run モード（`--enable-dry-run`）」とは別物です。

- `--enable-dry-run` で GUI を起動すると、承認フロー全体を練習できます。プレビュー・承認・実行はできますが、ドメイン DB は変更されません。
- `/write/dry-run` は、操作レコードも作らずに単発で入力検証だけを行います。

### 一括承認（`/write/batch`）

複数の承認待ち操作をまとめて承認できます。ただし条件があります。

- 対象は、一括承認が可能な低リスクの操作だけです。
- 高リスク操作、期限切れ、対象データが変わった操作は対象外です。
- 画面で対象を確認し、チェックボックスを選び、「最終確認しました」にチェックして「一括承認」を押します。
- **一括承認は「承認」だけです。実行は各操作の詳細画面で個別に行います。**
- 一括承認の結果は一覧で表示されます。失敗した操作は理由を確認します。

### 監査（`/write/audit`）

- 操作の作成・プレビュー・承認・実行などの履歴をハッシュチェーンで確認できます。
- 「ハッシュチェーン: 整合」と表示されれば、記録が改ざんされていないと判定されています。
- 「再検証」を押すと、その場で再確認できます。
- 不整合と表示された場合は、操作を続ける前にバックアップとログを確認してください。

### 実行履歴（`/write/history`）と通知（`/write/notifications`）

- `/write/history` は、実行が終わった操作の日時・ID・操作種別・結果・エラーを表示します。
- `/write/notifications` は、承認フローに関する通知を表示します。期限・試験の Smart Notifications とは別です。

### Undo（取り消し設計）について

操作詳細から確認できる Undo / Rollback は、現在 **取り消しを実行する機能ではありません**。画面にも「実際の取り消しは実行されません。訂正履歴を残す設計です。」と表示されます。

- 実行後にデータを戻したい場合は、Undo 画面に頼らず、新しい操作で訂正するか、バックアップから復元します。
- 操作を実行する前に、必ずプレビュー内容を確認してください。
- 大学ファイル移動には、失敗時の自動ロールバックがありますが、成功後の任意取り消し機能ではありません。

<a id="sec19"></a>
## 19. iPhone PWA と接続の注意

### 何ができるか

RyotaOS のローカル GUI は、iPhone の Safari からホーム画面に追加して、アプリのように開けます。ただし、個人データをキャッシュするオフラインアプリではありません。

### 接続前の確認

Mac 側で次を実行します。

```bash
.venv/bin/python -m ryotaos gui --readiness
.venv/bin/python -m ryotaos gui --readiness --json
.venv/bin/python -m ryotaos gui --check
.venv/bin/python -m ryotaos gui
```

- `--readiness` は、PWA の manifest、アイコン、Service Worker、CSP、安全設定などを確認します。
- すべて OK なら終了コード 0、要確認なら 2 です。
- GUI は loopback（既定 `127.0.0.1:8765`）で起動します。外部公開はしません。

### iPhone での手順

1. Mac で GUI を起動します。
2. Mac と iPhone をつなぐ経路を、ユーザー自身で用意します（同一ネットワーク、VPN、ユーザー管理のトンネルなど）。
3. iPhone の Safari で GUI を開きます。
4. 共有ボタンから「ホーム画面に追加」を選びます。
5. ホーム画面の RyotaOS を開きます。
6. 表示・スクロール・画面遷移を確認します。

### 注意

- RyotaOS は、ルーターのポート開放、公開トンネルの作成、HTTPS 証明書の自動設定、外部公開を行いません。接続経路とアクセス制御はユーザーが管理します。
- GUI は Host ヘッダーが loopback であることを確認します。ユーザー管理のトンネルやリバースプロキシが Host を書き換える場合、表示できないことがあります。
- **書き込み機能は loopback でのみ有効化できます。** トンネルやプロキシ経由の書き込みは、Host / Origin 検証で拒否されることがあります。検証を無効化しないでください。この環境で `invalid_origin` が発生した場合の原因は未確定です（[第17章](#sec17)・[第20章](#sec20)を参照）。
- Service Worker はページ・API・認証情報・`/write/*` をキャッシュしません。オフライン閲覧はできません。
- `localhost` / loopback 以外で Service Worker を登録するには HTTPS が必要です。HTTPS が必要な場合は、ユーザー管理のトンネルなどを使ってください。RyotaOS は TLS を自動設定しません。
- Mac がスリープすると GUI に到達できなくなります。スリープ解除後に再読み込みします。
- 到達できない場合、Service Worker が再起動を案内するページを表示することがあります。表示されない場合は Safari のエラー画面になります。GUI が起動しているか確認して再読み込みします。
- 書き込みモードのログインは最大30日の HttpOnly Cookie で保持されます。HTTPS では Secure 属性が付きます。
- オフラインキャッシュ、プッシュ通知、バックグラウンド同期、ネイティブアプリ化は対象外です。

### 安全チェックリスト

- [ ] `gui --readiness` が OK
- [ ] `gui --check` が成功
- [ ] Mac 側で GUI が loopback で起動している
- [ ] 外部公開の設定をしていない
- [ ] 書き込みが必要な場合、loopback 限定のフラグと承認フローを使っている
- [ ] Host / Origin 検証を無効化していない

詳しい仕様は [docs/pwa_iphone.md](pwa_iphone.md) を参照してください。

<a id="sec20"></a>
## 20. データとバックアップ・トラブルシューティング

### データの保存場所

既定の `data_root` は `data/` です。設定で変更している場合は、そのフォルダに読み替えてください。

| パス | 内容 |
|---|---|
| `config/settings.json` | データの保存先、監視、LLM の設定 |
| `config/courses.json` | 科目名・slug・ファイル名パターン |
| `config/university_layout.json` | 科目フォルダとサブフォルダの対応 |
| `data/jobs.db` | 講義処理ジョブ |
| `data/study.db` | 学習記録・学習 TODO・試験日・学習計画・計画レビュー |
| `data/fitness.db` | 筋トレ種目・セット・身体測定・体調 |
| `data/career.db` | 企業・応募・選考・面接・質問・就活 TODO |
| `data/knowledge.db` | 知識ソース・タグ |
| `data/focus.db` | 集中セッション・目標・中断・アプリ使用ログ・実験 |
| `data/improvement.db` | 改善提案・実験・計画調整案 |
| `data/gui_operations.db` | 承認操作・監査ログ・セッション情報 |
| `data/gui_auth_token` | 書き込みログイン用トークン（自分だけが読める権限） |
| `data/university/` | 科目フォルダ、講義動画・音声・文字起こし・ノート・過去問 |
| `data/university_organization/` | manifest / duplicates / plan / move_journal |
| `data/workspace/` | 生成したアプリ、Coding Agent、検証用ワークスペース |
| `data/builder/` | アプリ生成のレポート |
| `data/benchmark/` | Benchmark レポート |
| `data/self_improvement/runs/` | 自己改善の run |
| `data/logs/` | Coding Agent・実行トレース・失敗学習などのログ |
| `logs/` | アプリログ、Watcher ログ |
| `data/backups/` | `backup` CLI が作成する SQLite バックアップと履歴（個人データを含む） |

### SQLite のバックアップと復元 (`backup` CLI)

書き込み前や定期的な退避には、RyotaOS の `backup` コマンドを使います（詳細: `docs/backup_recovery.md`）。

```bash
# バックアップ作成（data_root 直下の DB）
.venv/bin/python -m ryotaos backup create --label "before study"

# 一覧・検証
.venv/bin/python -m ryotaos backup list
.venv/bin/python -m ryotaos backup verify <BACKUP_ID>
.venv/bin/python -m ryotaos backup restore-test <BACKUP_ID>

# 復元（まず dry-run。既存 DB を上書きするときだけ --replace と --confirm）
.venv/bin/python -m ryotaos backup restore <BACKUP_ID>
.venv/bin/python -m ryotaos backup restore <BACKUP_ID> --db study.db --replace --confirm

# 保持管理（--apply を付けるまで削除しない）
.venv/bin/python -m ryotaos backup prune --keep-last 14 --keep-days 30
```

- バックアップは既定で `data/backups/` に作られ、個人データを含みます。他人と共有・アップロードしないでください。
- SQLite は書き込み中でも安全な方式で取得されます。ただし復元時は GUI と Watcher を停止してください。
- 上書き復元の前には `pre-restore` バックアップが自動作成されます。復元後に GUI / Watcher は自動で再起動しません。
- ファイルも一緒に退避したい場合は `backup create --include-files PATH` を使います。大学データ全体や設定・ログもまとめたい場合は、下の `tar` 手順を使います。

### バックアップの手順

書き込みの前や、まとまった作業の前にバックアップします。

1. GUI が起動している場合は `Ctrl+C` で停止します。
2. Watcher が常駐している場合は停止します（`./services/downloads_watcher/service.sh uninstall` または `.venv/bin/python -m ryotaos watcher stop`。前景の `watcher run` は `Ctrl+C` で停止します）。
3. 個人データ・設定・ログをまとめてバックアップします。バックアップ先はリポジトリの外がおすすめです。

```bash
mkdir -p ~/RyotaOS-backups
tar -czf ~/RyotaOS-backups/ryotaos-$(date +%Y%m%d-%H%M%S).tgz data config logs
```

- バックアップには個人データと認証トークンが含まれます。他人と共有したり、クラウドへアップロードしたりしないでください。
- 必要に応じて `chmod 600` などで自分だけが読めるようにしてください。
- SQLite のデータは、書き込み中にコピーすると壊れることがあります。必ず GUI と Watcher を止めてからコピーしてください。
- データベースファイルを手作業で直接編集しないでください。

### 復元の手順

復元は慎重に行います。まず既存のデータを退避し、そのうえでバックアップを展開します。

```bash
.venv/bin/python -m ryotaos gui --check
mv data data.before-restore
mv config/settings.json config/settings.json.before-restore
tar -xzf ~/RyotaOS-backups/ryotaos-YYYYMMDD-HHMMSS.tgz -C .
.venv/bin/python -m ryotaos gui --check
```

- 復元後は必ず `gui --check` で読み取り確認をします。
- 問題があれば、退避した `data.before-restore` などに戻します。
- バックアップに含まれる認証トークンを使うと、以前のログイン状態と整合しない場合があります。その場合は `/write/login` で再ログインしてください。

### トラブルシューティング

#### 起動・セットアップ

| 症状 | 確認すること |
|---|---|
| `No module named ryotaos` と出る | リポジトリのフォルダで実行していますか。`.venv/bin/python -m ryotaos` を使っていますか。仮想環境を有効化する場合は `source .venv/bin/activate` を実行しましたか。 |
| `gui --check` で DB が無いと言われる | 学習・生活の DB は最初の記録で作られます。空でも正常な場合があります。 |
| ブラウザで開けない | GUI のターミナルが起動したままか確認します。`http://127.0.0.1:8765`（または指定したポート）を開きます。 |
| ポートが使用中 | `gui --port 8899` のように別ポートで起動します。他のプロセスを勝手に終了しないでください。 |
| `loopback ホストでのみ起動できます` | `127.0.0.1` / `localhost` / `::1` を指定します。外部公開用の Host は使えません。 |
| 書き込みフラグの同時指定エラー | `--enable-...` は1つだけ指定します。GUI を停止して目的のモードで起動し直します。 |

#### ログイン・セッション

| 症状 | 確認すること |
|---|---|
| トークンが分からない | 書き込みモードで GUI を起動した後、`cat data/gui_auth_token` で確認します。他人に見せないでください。 |
| `セッションが無効または期限切れです` | 再度 `/write/login` でログインします。Cookie を消した場合も再ログインです。 |
| ログインに失敗する | トークンの余分な空白・改行を確認します。短時間に10回失敗すると5分ほど待つ必要があります。 |
| `CSRF トークンが一致しません` / `invalid_csrf` | ページを再読み込みし、同じサーバーと同じブラウザで操作します。古いタブを使い回さないでください。 |
| `--enable-domain-write` で起動したのに `/write/personal` が使えない | 正しい書き込みモードで起動しているか確認します。Focus 専用モードではドメイン書き込みはできません。 |

#### Host / Origin / リクエスト検証

| 症状 | 確認すること |
|---|---|
| `invalid_host` | 起動時の URL と同じホスト名・ポートで開いていますか。`127.0.0.1` と `localhost` を混ぜていませんか。プロキシが Host を書き換えていませんか。 |
| `invalid_origin` | 原因未確定の項目です。まず起動時表示の URL（例: `http://127.0.0.1:8765`）をそのまま使います。ホスト名・ポート・http/https を統一し、トンネルやプロキシを使わずに直接アクセスして確認します。それでも続く場合は、検証を無効化せず、表示された相関IDと操作手順を控えてください。 |
| `invalid_fetch_site` | 別サイトからフォーム送信していませんか。RyotaOS の同じ画面から操作してください。 |
| `invalid_content_type` | 通常のブラウザのフォームから操作してください。手作りのリクエストや別ツールからの送信は受け付けません。 |
| `body_too_large` | 入力が長すぎます。本文やメモを短くしてください。 |

**`invalid_origin` についての補足**: 現在の実装は、起動時のホスト・ポートに対応する HTTP の Origin だけを許可します。別名のホスト名（`localhost` と `127.0.0.1`）、異なるポート、HTTPS 経由、プロキシによる Origin / Host の書き換えなどが一致しないと拒否されます。ユーザー環境で発生した場合の原因はまだ確定していません。セキュリティ機構を回避する方法は提供しません。

#### 承認・実行

| 症状 | 確認すること |
|---|---|
| `対象データが変更されました。再プレビューが必要です。` | プレビュー後に元データが変わりました。内容を確認して再プレビューし、承認し直します。 |
| `EXPIRED` になる | プレビューは約30分、承認から実行までは約10分で期限切れです。新しい操作を作ります。 |
| 承認ボタンが出ない | 状態が `PREVIEWED` でない、期限切れ、またはすでに承認済みです。状態を確認します。 |
| 二重実行が拒否される | 承認トークンは一度だけです。`/write/history` で実行結果を確認します。 |
| `EXECUTION_UNKNOWN` | 実行結果が確定していません。自動で再実行せず、元データ・履歴・エラーを確認してから判断します。 |
| 一括承認の対象に表示されない | 高リスク、期限切れ、対象変更済みの操作は一括承認できません。個別に操作します。 |
| 一括承認後にデータが変わっていない | 一括承認は承認だけです。各操作の詳細画面から「実行」を行います。 |
| Undo しても戻らない | 現在の Undo は設計確認用で、実際の取り消しは行いません。訂正操作またはバックアップ復元を使います。 |

#### 学習・試験・知識・改善

| 症状 | 確認すること |
|---|---|
| `study plan show` でエラー | `--course` か、完全な `--plan-id` を指定します。短縮 ID は使えません。 |
| `計画が見つかりません` | `study plan list` で計画 ID を確認します。科目名の表記も確認します。 |
| `Knowledge DB が見つかりません` | まだ知識ソースがありません。`knowledge add` または `knowledge import` で作成します。 |
| 改善提案が出ない | データ不足やサンプル不足です。提案が0件でも正常です。無理にデータを作らず、記録を増やします。 |
| 実験の結果が「効果不明」 | 開始前と実施中の両期間に3件以上のサンプルが必要です。因果関係を断定しません。 |
| `fitness body log --help` でエラー | ヘルプ表示の既知の不具合です。`fitness body log --weight 70.5 --fat 18` のように、`--help` を付けずに実行します。 |

#### 講義・大学データ

| 症状 | 確認すること |
|---|---|
| 科目を判定できない / `NEEDS_REVIEW` | `config/courses.json` の登録とファイル名を確認します。推測で科目を決めることはできません。 |
| 音声化・文字起こしが失敗する | `ffmpeg`、`mlx-whisper`、空の結果、権限を確認します。元動画は移動されません。 |
| Watcher が動かない / `Operation not permitted` | macOS の「フルディスクアクセス」に `/bin/bash` を追加します。launchd の状態とログも確認します。 |
| 原本が `lectures/` に移動しない | Watcher は `watcher.auto_move: false` が既定です。手動の `lecture process` では既定で移動します。`--no-move` を付けていませんか。 |
| 大学ファイル移動の承認で失敗する | スキャン後にファイルが変わっています。`university scan` で計画を作り直し、新しい承認依頼を作ります。 |
| 大学整理で `review` が多い | 講義回・Part・年度などの情報が足りないか、移動先に同名ファイルがあります。ファイル名と計画を確認します。 |

#### アプリ生成・Agent・PWA

| 症状 | 確認すること |
|---|---|
| アプリ生成でエラー | 要件に TODO/タスク または 筋トレ/fitness/workout が含まれていますか。既存ワークスペース名と重複していませんか。 |
| アプリ生成のテスト結果が「未実行」 | GUI の生成画面はテストを実行しません。`code e2e` で別途検証します。 |
| Agent の画面が空 | まだ実行履歴やログがありません。ファイルや DB は自動作成されません。 |
| 設計レビューが出ない | タスクを入力して送信します。長すぎる場合は500文字以内にします。 |
| iPhone で開けない | GUI が起動しているか、Mac がスリープしていないか、接続経路が正しいか確認します。`gui --readiness` も確認します。 |
| iPhone でログインできない / Host・Origin エラー | トンネルやプロキシが Host / Origin を書き換えている可能性があります。書き込みは loopback 限定です。検証を無効化せず、直接アクセスで確認します。 |
| PWA なのにオフラインで使えない | 個人データと認証情報をキャッシュしない設計です。オフライン閲覧はできません。GUI を起動して再読み込みします。 |

### サポートに情報を伝えるとき

次の情報を伝えると確認しやすくなります。

- `ryotaos --version` の結果
- 実行したコマンド、または開いていた画面の URL
- 表示されたエラーメッセージ
- 書き込み画面の相関ID（表示された場合）
- 再現するまでの手順

**次の情報は含めないでください。**

- `data/gui_auth_token` の内容
- パスワード・認証 Cookie
- 個人データの本文・バックアップファイル
- スクリーンショットに写った個人情報やトークン

### 既知の制限

- GUI から追加・変更できる操作は allowlist に限定されています。企業・応募・面接・質問の登録、学習計画の再計画、体調記録などは CLI を使います。
- GUI の Undo は取り消しを実行しません。
- アプリ生成は TODO と筋トレ管理の2種類のテンプレートのみです。
- 講義動画の自動監視と文字起こしは macOS 向けです。Docker の対象外です。
- オフライン閲覧、プッシュ通知、バックグラウンド同期、ネイティブアプリ化は未対応です。
- 外部公開、認証方式の自動変更、HTTPS 証明書の自動設定は行いません。
- `invalid_origin` のユーザー環境での原因は未確定です。回避策は提供しません。
- `fitness body log --help` のヘルプ表示には既知の不具合があります。記録コマンド自体は動作します。
- `docs/current_status.md` は基準コミットが古く、現在のすべての機能を反映していません。最新の操作は本書と各機能の docs を参照してください。

### より詳しい資料

- [README.md](../README.md): セットアップとコマンド集
- [docs/approval_first_gui_write.md](approval_first_gui_write.md): 承認フローの設計思想（初期設計のため、未実装と書かれた項目は現在の実装と異なります）
- [docs/approval_first_gui_write_review.md](approval_first_gui_write_review.md): 書き込み機能のレビューと制約
- [docs/university_organization.md](university_organization.md): 大学整理と承認付き移動
- [docs/local_coding_agent.md](local_coding_agent.md): Local Coding Agent
- [docs/agent_control_center.md](agent_control_center.md): Agent Control Center
- [docs/pwa_iphone.md](pwa_iphone.md): iPhone PWA
- [docs/improvement_real_use.md](improvement_real_use.md): 改善システムの実利用手順
- [docs/focus_system.md](focus_system.md): Focus System
