
# RyotaOS

Personal Operating System

## ユーザーマニュアル

プログラミングの知識がない人向けの操作手順（GUI・CLI・承認フロー・トラブル対処）は [docs/user_manual.md](docs/user_manual.md) を参照してください。

## Vision

Automate recurring tasks in:

- Study
- Fitness
- Career
- Development
- Knowledge Management

## Development Style

Usage Driven Development

Problem
↓
Issue
↓
Implementation
↓
Automation

## Workflow

Issue
↓
Branch
↓
Implementation
↓
Pull Request
↓
Review
↓
Merge

## コマンド集

### セットアップ
```bash
brew install fswatch ffmpeg
```

### CLI (Lecture Pipeline)
講義動画を「科目判定 → 音声化 → 文字起こし → 科目フォルダへ配置」まで1コマンドで処理する。ジョブ状態は SQLite (`data/jobs.db`) に保存される。
```bash
cp config/settings.example.json config/settings.json   # 初回のみ。パスを変えたいときだけ編集
python3 -m ryotaos lecture process ~/Downloads/Tp9-2026-3.mp4
python3 -m ryotaos lecture process <動画> --course operating_system --dry-run
python3 -m ryotaos lecture process <動画> --no-move      # 原本を lectures/ へ移動しない
python3 -m ryotaos lecture process <動画> --force        # 既存の音声・文字起こしを作り直す
python3 -m ryotaos lecture batch ~/Downloads --pattern 'Tp9*.mp4'
python3 -m ryotaos jobs list
python3 -m ryotaos jobs retry <JOB_ID>
python3 -m ryotaos skills list
python3 -m ryotaos skills specs            # Agent 向けの Skill 仕様一覧
python3 -m ryotaos skills specs --json
```
- 科目を判定できない・複数一致した動画は原本を動かさず `NEEDS_REVIEW` として記録する
- 音声化・文字起こしが両方成功したときだけ原本を `lectures/` へ移動する。失敗時は元の場所に残る
- 同じ動画の再実行はジョブと出力を確認してスキップする。`--force` なしで既存出力を上書きしない
- 設定は `config/settings.json`（環境変数 `RYOTAOS_DATA_ROOT` などでも上書き可）。個人パスはGit管理しない

### Course Generator (skills/university)
科目フォルダを標準構成(lectures, audio, transcripts, notes, assignments, anki, exams)で作成し、`config/courses.json` に登録する。
```bash
python3 skills/university/course_generator.py "マルチメディア情報処理"   # フォルダ名を聞かれる(科目ごとに初回のみ)
python3 skills/university/course_generator.py "機械学習" --slug machine_learning
python3 skills/university/course_generator.py "機械学習" --pattern ML --pattern "機械学習"
python3 skills/university/course_generator.py --resolve "マルチメディア情報処理第2回.mp4"   # 科目のフォルダ名を表示
python3 skills/university/course_generator.py --resolve "Tp9-2026-3.mp4" --json
```
- macOS では `python` ではなく `python3`
- 既にある科目は中身に触れず、足りないサブフォルダだけを作る
- 判定パターンは `config/courses.json` の `filename_patterns`。未指定なら科目名を使う
- `--resolve` は、ファイル名がパターンで始まり、直後が「第1回」「_2」「 2」「(1)」などの区切りのときだけ一致(推測しない)。全角/半角は正規化する
- 複数の科目に一致した場合は `ambiguous` として保留し、勝手に決めない。`--json` で候補を確認できる
- 見つからなければ終了コード 1

### Downloads Watcher (services/downloads_watcher)
Downloads 直下の講義動画を検知し、ダウンロード完了を確認して Lecture Pipeline を自動実行する。
```bash
./services/downloads_watcher/downloads_watcher.sh            # 前景で常駐。停止は Ctrl+C
./services/downloads_watcher/downloads_watcher.sh --once     # 1回だけスキャン
python -m ryotaos watcher run --once --dry-run               # 判定だけ確認
```
- `.crdownload` / `.download` / `.part` / `.tmp` と隠しファイルは対象外
- 10秒間隔×3回、サイズと更新時刻が同じで、かつ30秒以上更新がなければ完了とみなす（設定で変更可）
- 監視開始前に置かれていた動画も処理する。1件失敗しても監視は継続する
- 科目を判定できない動画は原本を動かさず `NEEDS_REVIEW` として記録し、同じ内容の再警告を抑制する（再起動後も抑制）
- 原本の自動移動は既定で無効（`watcher.auto_move: false`）。整理計画を承認するまで有効にしない
- 置き場は `config/settings.json` の `data_root` / `university_root` / `downloads_dir` で変更できる

### University Organization (読み取り専用 CLI / GUI + 承認付き移動)
大学データの実ファイルを変更せず、manifest・重複レポート・移動計画を確認する。
```bash
python3 -m ryotaos university plan                 # 移動計画だけを表示（書き込みなし）
python3 -m ryotaos university plan --json
python3 -m ryotaos university scan                 # manifest / duplicates / plan を保存
python3 -m ryotaos university scan --json
python3 -m ryotaos university move                 # 移動プレビュー（読み取り専用）
python3 -m ryotaos university move-request         # 高リスク承認依頼を作成
python3 -m ryotaos university move-approve <operation_id> \
  --confirm-phrase <phrase> --reauth --confirm     # 承認後に action=move だけを実行
```
- 出力先は既定で `data_root/university_organization/` の JSON 3ファイル。元データのフォルダには書き込まない
- GUI の `/university` でも保存済み計画（未保存ならライブ計画）を読み取り専用でプレビューできる
- P2 の実移動は高リスク承認（再認証・確認フレーズ・一回限りトークン）後のみ実行する。`review` / `skip_duplicate` は実行せず、上書き・シンボリックリンク追跡は行わない
- 実行時は計画指紋と各ファイルの SHA-256 を再検証し、失敗時は移動済みファイルをロールバックして `data_root/university_organization/move_journal.jsonl` に記録する。成功後はレポートを再生成する
- シンボリックリンクは辿らず、隠しファイルとネストした Git リポジトリは除外する
- ファイル名は NFKC 正規化し、`config/courses.json` のパターンと `config/university_layout.json` の科目別対応表で判定する。曖昧・不明は推測せず `review` にする
- 命名は `科目名_第XX回_PartXX_資料種類.拡張子` に統一し、Manifest に元ファイル名・提案ファイル名・科目・講義回・Part・年度・資料種類・SHA-256・要確認を保存する
- 重複は全スキャンファイルの SHA-256 を比較し、削除せず `skip_duplicate` として報告する（詳細: `docs/university_organization.md`）

### 開発フロー
```bash
git checkout main
git fetch origin && git merge --ff-only origin/main
git checkout -b feature/<Issue番号>-<名前>
# 実装 → 動作確認
git add <ファイル>
git commit -m "feat: ... (#<Issue番号>)"
git push -u origin feature/<Issue番号>-<名前>
# GitHubでPR作成(本文に Closes #<Issue番号>)
```

### ファイルを探す
```bash
mdfind -name "ファイル名"
open -R <パス>   # Finderで表示
```

### Video To Audio (skills/media)
動画から音声(m4a / AAC 128kbps)を取り出す。既存の音声は `--force` なしで上書きしない。
```bash
python3 skills/media/video_to_audio.py data/university/<科目>/lectures/<動画>.mp4 --out-dir data/university/<科目>/audio
python3 skills/media/video_to_audio.py <動画>.mp4 --force   # 既存の音声を作り直す
python3 skills/media/video_to_audio.py <動画>.mp4 --json    # 機械可読な結果
```
- 変換中は一時ファイルに書き、ffprobe で音声ストリームと長さを検証してから改名する
- 失敗時は出力を残さない（元の動画には触れない）

### Transcribe (skills/university)
音声ファイルをローカルで文字起こしして、.txt を出力する(Apple Silicon、mlx-whisper)。
```bash
source .venv/bin/activate    # ターミナルを開き直したときに毎回必要
python skills/university/transcribe.py data/university/<科目>/audio/<音声ファイル>.m4a
```
- 出力先は、音声が `audio/` にあれば隣の `transcripts/`、それ以外は音声と同じフォルダ(`--out-dir` で指定可)
- 既定のモデルは medium(1時間半の講義で約9分)。初回のみモデル(約1.5GB)をダウンロードする
- 出力は `[hh:mm:ss] 本文` の形式で、1行ずつ時刻が付く
- 出力済みの場合はスキップする(`--force` で上書き)
- 空の結果は失敗として扱い、完成ファイルを残さない。`--json` で機械可読な結果を出せる

### Lecture Summarizer (skills/university)
時刻付き文字起こしから、ローカルで要約(Markdown + JSON)を生成する。外部 API は使わない。
```bash
python3 skills/university/summarize.py data/university/<科目>/transcripts/<文字起こし>.txt
python3 skills/university/summarize.py <文字起こし>.txt --max-points 15 --json
python3 skills/university/summarize.py <文字起こし>.txt --out-dir <出力先> --force
```
- 出力は `transcripts/` の隣の `notes/` に `<名前>.summary.md` と `.summary.json`
- 重要文・キーワード・タイムスタンプ付き要点・章立てを抽出する(意味的要約ではない)
- 既存の要約は `--force` なしで上書きしない
- 文字起こし本文を外部へ送信しない

### Markdown Note Generator (skills/university)
文字起こしと要約から、科目ノート(`notes/<名前>.md`)を生成する。要約がなくても抜粋と全文で作れる。
```bash
python3 skills/university/note_generator.py data/university/<科目>/transcripts/<文字起こし>.txt
python3 skills/university/note_generator.py <文字起こし>.txt --summary <要約JSON>
python3 skills/university/note_generator.py <文字起こし>.txt --out-dir <出力先> --force
```
- 要約 JSON は同じ `notes/` から自動検出する。`--summary` で明示もできる
- 概要・キーワード・タイムスタンプ付き要点・折りたたみ全文を含む
- 既存ノートは `--force` なしで上書きしない
- 要約・文字起こしは変更しない

### Study Tracker (CLI)
学習時間・ページ・タスク・試験日を、講義ジョブとは分離した `data/study.db` に記録する。
```bash
python3 -m ryotaos study log operating_system --minutes 45 --start-page 98 --end-page 100
python3 -m ryotaos study status
python3 -m ryotaos study status --course operating_system --since 2026-12-01 --json
python3 -m ryotaos study task add operating_system "p101-110" --due 2026-12-20
python3 -m ryotaos study task list
python3 -m ryotaos study task done <TASK_ID>
python3 -m ryotaos study task carry
python3 -m ryotaos study exam add operating_system --date 2026-12-20 --range "第1回〜第10回"
python3 -m ryotaos study exam list --upcoming
```
- 日付は `YYYY-MM-DD`。省略時は今日
- 同じ学習記録の重複登録は拒否する
- `study.db` は `jobs.db` と分離し、既存ジョブを変更しない
- 破壊的スキーマ変更は行わず、`PRAGMA user_version` で管理する

### Study Planner (CLI)
試験日・残ページ・1日の時間・難易度・休日から、日別の学習計画と復習日を作る。
```bash
python3 -m ryotaos study plan create operating_system \
  --material "教科書" --start-page 98 --end-page 260 \
  --exam 2026-01-20 --daily-minutes 60 --difficulty normal
python3 -m ryotaos study plan show
python3 -m ryotaos study plan today
python3 -m ryotaos study plan replan --course operating_system --current-page 120
python3 -m ryotaos study plan list
```
- 復習日は4学習日ごと。`--no-review` で無効化
- `--rest-days 6,7` で土日を休みにする（1=月〜7=日）
- 計画は revision を増やして履歴保存し、旧計画は `superseded` になる
- 再計画時は旧計画の未完了タスクを `cancelled` にし、二重登録しない
- `--today YYYY-MM-DD` / `--from YYYY-MM-DD` で日付を固定できる（テスト用）

### Anki Generator (CLI)
要約 JSON または Markdown ノートから、Anki に取り込める Q/A・cloze 候補を TSV で出力する。Anki への自動書き込みは行わない。
```bash
python3 -m skills.university.anki_generator \
  data/university/operating_system/notes/lecture.summary.json
python3 -m skills.university.anki_generator \
  data/university/operating_system/notes/lecture.md --style cloze
python3 -m skills.university.anki_generator <input> --style both --out-dir /tmp/anki
```
- 出力は `Front<TAB>Back<TAB>Tags<TAB>Reference` の4列（ヘッダーなし）
- `Reference` に元ファイルとタイムスタンプを保持する
- 重複候補を抑制し、`--force` なしで既存 TSV を上書きしない
- 既定の出力先は `notes/` の隣の `anki/`、ファイル名は `<stem>.tsv`
- 自動生成カードは候補として扱い、Anki 側で選択・編集する

### Study Analytics (CLI)
学習記録・タスク・試験・計画を読み取り、期間別の学習量、期限切れ、試験までの残り、計画不足、推奨アクションを表示する。
```bash
python3 -m ryotaos study analytics
python3 -m ryotaos study analytics --days 14 --json
python3 -m ryotaos study analytics --course operating_system --today 2026-12-14
```
- 期間合計、科目別の偏り、学習日数、連続学習日数を集計する
- 未完了タスクを期限切れ・今日・今後7日に分け、期間内の完了数も表示する
- 直近の試験と、対応する学習計画の不足ページを表示する
- 記録不足や計画なしは推奨アクションとして示し、断定的な苦手判定はしない
- `study.db` の読み取りのみ。スキーマ変更・外部 API 使用はなし
- `--today YYYY-MM-DD` で基準日を固定できる（テスト用）

### Planning System (CLI)
今日の TODO、今後7日の予定、優先順位、繰越、日次/週次レビューをまとめて扱う。学習計画・学習分析を再利用し、`data/study.db` に計画用のデータを追加する。
```bash
python3 -m ryotaos planning today
python3 -m ryotaos planning today --date 2026-12-14 --json
python3 -m ryotaos planning week --days 7
python3 -m ryotaos planning week --start 2026-12-14 --days 3 --json
python3 -m ryotaos planning task add operating_system "p98-p100" --due 2026-12-14 --minutes 30 --priority high
python3 -m ryotaos planning capacity set 2026-12-14 --minutes 120 --note "図書館"
python3 -m ryotaos planning capacity list --from 2026-12-14
python3 -m ryotaos planning carry --date 2026-12-14 --days 3
python3 -m ryotaos planning review daily
python3 -m ryotaos planning review weekly
python3 -m ryotaos planning review list --kind daily
```
- 日付境界は `Asia/Tokyo`。保存時刻は既存どおり UTC
- 優先順位は `high` / `normal` / `low`。期限切れ → 今日 → 今後 の順に、優先度・期限で並べる
- 1日の既定学習可能時間は 120 分。`planning capacity set` で日ごとに上書きできる
- 繰越は翌日以降に最大 3 件/日、合計 10 件まで。計画タスクは直接動かさず `study plan replan` を使う
- 日次レビューは実績・未完了・明日の候補・推奨アクションを保存する。週次レビューは月曜始まり
- `data/study.db` は v3 へ非破壊移行（`planning_capacity` / `planning_reviews` / `task_moves` を追加）
- Skill Registry では `university.planning` として利用できる。`replan` と `analytics` は既存 Skill / 分析へ委譲する

### Fitness System (CLI)
筋トレの種目・セット、体重・体脂肪率、睡眠・疲労を記録し、種目ごとの漸進的負荷の目安と期間別の分析を表示する。`jobs.db` / `study.db` とは分離した `data/fitness.db` に保存する。
```bash
python3 -m ryotaos fitness exercise add ベンチプレス --muscle-group chest
python3 -m ryotaos fitness exercise list
python3 -m ryotaos fitness log ベンチプレス --date 2026-12-14 --weight 60 --reps 8 --rpe 8 --kind push
python3 -m ryotaos fitness sets --exercise ベンチプレス
python3 -m ryotaos fitness body log --weight 70.5 --fat 18
python3 -m ryotaos fitness body list
python3 -m ryotaos fitness wellness log --sleep 7 --fatigue 5
python3 -m ryotaos fitness status --days 7
python3 -m ryotaos fitness suggest ベンチプレス
python3 -m ryotaos fitness analytics --days 28
python3 -m ryotaos fitness analytics --days 28 --json
```
- 種目、日付ごとのセッション区分（`push` / `pull` / `legs` / `upper` / `lower` / `full` / `cardio` / `other`）、セット、重量、回数、RPE、ウォームアップを記録する
- `status` は期間別のセッション数、セット数、レップ、ボリューム、部位別、体重・体脂肪率の変化、体調を表示する
- `suggest` は決定論的な目安を返す。前回 8 回以上なら上半身 +2.5kg / 脚 +5kg、8 回未満なら同じ重量で回数 +1、自重種目は回数 +1、RPE 9 以上は据え置き
- 高 RPE・疲労度 8 以上・連続 6 日以上は休養を促す警告を出す。提案は医療的助言ではなく、痛みや不調があれば中止する前提
- `analytics` は前期間とのセッション/ボリューム比較、週別推移、部位別・種目別集計、全期間の推定1RM最高記録（Epley）、体重・体脂肪率の変化、睡眠・疲労平均を返す。ウォームアップは集計から除外する
- `analytics` は読み取り専用で、DBが無い場合は作成せず「記録がありません」を返す。集計は決定的で外部API・LLMを使わない
- 外部 API・LLM 不使用。既存記録の上書き・削除はせず追記のみ
- Skill Registry では `health.fitness` として利用できる

### Career System (CLI)
就職活動の企業情報、応募、選考ステータスと履歴、ES提出期限、面接日程、質問・逆質問、企業研究メモ、TODO、活動分析を `data/career.db` に保存する。
```bash
python3 -m ryotaos career company add テスト株式会社 --industry IT --location 東京 --notes "研究メモ"
python3 -m ryotaos career company list --query IT
python3 -m ryotaos career company edit テスト株式会社 --location 大阪
python3 -m ryotaos career company show テスト株式会社
python3 -m ryotaos career applications add テスト株式会社 エンジニア --status APPLIED --es-deadline 2026-12-20 --date 2026-12-14
python3 -m ryotaos career applications list --status INTERVIEW
python3 -m ryotaos career applications status <APP_ID> INTERVIEW --date 2026-12-15 --note "一次面接へ"
python3 -m ryotaos career applications history <APP_ID>
python3 -m ryotaos career applications show <APP_ID>
python3 -m ryotaos career interview add <APP_ID> --scheduled "2026-12-20 14:00" --round 1次
python3 -m ryotaos career interview list --upcoming
python3 -m ryotaos career interview complete <INTERVIEW_ID>
python3 -m ryotaos career question add <APP_ID> "評価制度は？" --kind reverse --interview <INTERVIEW_ID>
python3 -m ryotaos career question answer <QUESTION_ID> --answer "面接で確認する"
python3 -m ryotaos career task add "ESを添削する" --application <APP_ID> --due 2026-12-18 --priority high --minutes 60
python3 -m ryotaos career deadlines --days 14
python3 -m ryotaos career summary --days 30
```
- 選考ステータスは `INTERESTED` / `APPLIED` / `DOCUMENT_SCREENING` / `APTITUDE_TEST` / `INTERVIEW` / `OFFER` / `REJECTED` / `WITHDRAWN`
- ステータス変更は `status_events` に履歴として残し、初回登録も履歴化する
- 企業は正規化名、応募は企業×職種で重複登録を防止する。既存データは削除せず更新のみ
- 日付は `YYYY-MM-DD`、面接日時は Asia/Tokyo の ISO 8601（`+09:00`）で保存・表示する
- 面接の質問（`asked`）と逆質問（`reverse`）を回答・状態つきで管理する
- `deadlines` は ES期限・面接・TODOを期限順に表示し、`summary` はステータス別件数、面接、期限切れ、TODO、停滞応募、警告、推奨アクションを返す
- TODOは Planning System と揃えた `due_on` / `priority` / `estimated_minutes` を持ち、`--json` で連携可能。DB間の自動書き込みはしない
- 個人情報はローカルのみ。外部 API への自動送信はしない
- Skill Registry では `career.applications` / `career.interviews` / `career.analytics` として利用できる

### Daily Assistant (CLI / GUI)
学習・復習・試験・課題・就活を横断し、今日の優先事項を読み取り専用でまとめる。DB が無い場合は作成しない。
```bash
python3 -m ryotaos daily
python3 -m ryotaos daily --json
python3 -m ryotaos daily --today 2026-12-15
python3 -m ryotaos agent ask "今日のまとめ"
```
- 期限切れ、今日、7日以内の課題、30日以内の試験、面接、ES期限を優先度スコア順に表示する
- 筋トレ予定・開発Issue・目標はデータ源が未接続のため「未登録」と表示し、推測で埋めない
- Personal Insights の改善提案・推奨集中時間・データ不足も表示し、根拠と制約を明示する
- GUI の `/daily` と、Main Agent の `今日のまとめ` から同じサマリを利用できる
- Skill Registry では `daily.summary` として利用できる

### Personal Improvement Loop (CLI / Approval)
行動分析から改善提案を生成・保存し、採用・拒否・変更を Approval-first Write で管理する。
```bash
python3 -m ryotaos improvement generate
python3 -m ryotaos improvement list --status PROPOSED
python3 -m ryotaos improvement show <proposal_id>
python3 -m ryotaos improvement experiments
python3 -m ryotaos improvement experiment-show <experiment_id>
python3 -m ryotaos improvement plan-adjust --plan-id <plan_id>
python3 -m ryotaos improvement plan-adjustments
python3 -m ryotaos improvement plan-adjustment-show <adjustment_id>
python3 -m ryotaos agent ask "今週の勉強どう？"
python3 -m ryotaos agent ask "行動パターン"
python3 -m ryotaos agent ask "先週と比較"
python3 -m ryotaos agent ask "改善提案"
python3 -m ryotaos agent ask "実験結果"
python3 -m ryotaos agent ask "適応計画"
python3 -m ryotaos agent propose "改善提案 <proposal_id> を採用して"
```
- 提案は実測根拠・対象指標・基準値・期待方向・確信度を持ち、重複生成しない
- 採用・拒否・変更は `ApprovalFlow` 経由のみ。CLI に直接変更コマンドは置かない
- 採用済み提案は前後期間の実測値と比較する実験を実行でき、サンプル不足時は効果不明・因果断定なし
- Adaptive Planning は評価済み実験から小幅な計画調整案を保存し、承認フロー経由でのみ既存 replan を適用する
- 読み取り専用 Skill `personal.improvement` が分析・行動パターン・提案・実験・調整案を返す。自然言語の採用/拒否・実験開始/終了/評価・計画調整案の適用/拒否は操作案のみを作り、DB変更せず承認フローへ渡す。対象が曖昧なら確認を返す
- 詳細は `docs/improvement_loop.md`
- 実データでの記録開始、承認操作、7日間の検証計画は `docs/improvement_real_use.md`

### Behavior Analysis (CLI)
学習・集中ログを読み取り専用で詳細分析し、時間帯・アプリ利用・中断・再開・計画達成・進捗・休憩・曜日・予定差を表示する。
```bash
python3 -m ryotaos behavior
python3 -m ryotaos behavior --days 30 --today 2026-12-17
python3 -m ryotaos behavior --json
```
- 集中傾向は5セッション以上、進捗比較は3セッション以上で判断し、不足時はデータ不足と明示する
- アプリ利用時間を無駄と断定せず、用途確認の質問を返す。同意が無効なアプリログは出力しない
- 中断後の復帰時間は一時停止から再開までの代理指標として表示する
- 詳細は `docs/behavior_analysis.md`

### Personal Insights (CLI)
学習・集中・筋トレ・就活の既存データを横断し、実測値だけを根拠に改善提案を表示する読み取り専用分析。
```bash
python3 -m ryotaos insights
python3 -m ryotaos insights --days 30 --today 2026-12-17
python3 -m ryotaos insights --json
```
- DB が無い場合は作成せず、`unavailable` / `insufficient` としてデータ不足を明示する
- すべての提案に実データの件数・数値を根拠として付ける。因果関係や心理状態は推定しない
- 既存 DB は読み取り専用で開き、書き込み・更新・通知送信は行わない
- GUI の `/insights` から同じ分析結果を閲覧できる
- 詳細は `docs/personal_insights.md`

### Smart Notifications (CLI / GUI / Agent)
学習・就活の期限、試験、面接を横断し、重大度付きの通知候補を読み取り専用で表示する。外部通知・メール送信・既読保存は行わない。
```bash
python3 -m ryotaos notify
python3 -m ryotaos notify --days 7 --limit 20
python3 -m ryotaos notify --today 2026-12-15 --json
python3 -m ryotaos agent ask "通知"
python3 -m ryotaos agent ask "7日以内のアラート"
```
- 期限切れは `critical`、当日・3日以内は `high`、7日以内は `medium`、それ以降は `low`
- 種別（課題・タスク・試験・面接・ES期限・復習）、期限、残り日数、理由、推奨アクションを表示する
- 学習タスクと課題など同じ内容の重複を1件にまとめる
- DB が無い場合は作成しない。既存 DB は読み取り専用で開く
- GUI の `/notifications` で確認できる。外部への通知送信は行わない
- Skill Registry では `personal.notifications` として利用できる

### Exam Question Generator (CLI / GUI / Agent)
ノートと過去問から、出典・解答・解説付きの試験問題をローカル決定論で生成する。外部 API / LLM / DB 書き込みは使わない。
```bash
python3 -m ryotaos exam generate operating_system
python3 -m ryotaos exam generate OS --limit 10 --json
python3 -m ryotaos exam generate OS --notes note.md --past-exam past.md
python3 -m ryotaos exam generate OS --out questions.md
python3 -m ryotaos exam generate OS --out questions.json --force
python3 -m ryotaos agent ask "「OS」の試験問題を作って"
```
- ノートの見出し・定義（`用語: 説明`）・箇条書き・強調語（`**用語**`）から短答/用語/穴埋め問題を生成する
- 過去問は `Q:` / `A:` / `解説:`（`問:` / `答:` も可）形式を解析する
- 既定では `data/university/<slug>/notes/*.md` と `exams/**/*.{md,txt}` を自動探索する。生成物は `exams/generated/` に置き、自動探索から除外する
- `--out` 指定時のみ保存し、既存ファイルは `--force` なしで上書きしない
- Study Analytics を読み取り専用で参照し、期限切れ・試験までの日数・計画不足・学習記録の有無から弱点候補を表示する
- 解答履歴は保存しないため、正答率ベースの弱点分析は行わない。出典のない問題は生成しない
- GUI の `/exam` で科目を選んで生成できる。結果は保存しない
- Skill Registry では `university.exam` として利用できる

### Local Coding Agent (CLI)
Ollama のローカルモデルと安全な Tool を使い、`data/workspace` 配下でコード生成・テスト・修正を行う。RyotaOS 本体は書き換えない。
```bash
python3 -m ryotaos llm status
python3 -m ryotaos llm models
python3 -m ryotaos code agent --task "FizzBuzz の関数と pytest テストを作り、テストを通して" --workspace fizzbuzz
python3 -m ryotaos code agent --task-file task.md --workspace demo --model qwen2.5-coder:14b --review --design
python3 -m ryotaos code requirements --task "FizzBuzz の CLI と pytest テストを作る"
python3 -m ryotaos code design --task "FizzBuzz の CLI と pytest テストを作る"
python3 -m ryotaos code design --task "FizzBuzz の CLI と pytest テストを作る" --llm --model gemma2:2b --max-roles 4
python3 -m ryotaos code pr-plan --workspace demo --review --design
python3 -m ryotaos code evaluate --task "hello.py を作る" --model gemma2:2b --model qwen2.5-coder:14b
python3 -m ryotaos code ab-eval --task "FizzBuzz の関数と pytest テストを作り、テストを通して" --workspace ab-eval-live --model qwen2.5-coder:14b
python3 -m ryotaos code benchmark --list
python3 -m ryotaos code benchmark --workspace bench-all --model qwen2.5-coder:14b
python3 -m ryotaos code benchmark --suite unseen --list
python3 -m ryotaos code benchmark --suite unseen --workspace unseen-qwen --model qwen2.5-coder:14b
python3 -m ryotaos code failures --task "pytest の失敗を修正する" --json
python3 -m ryotaos code team --task "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って"
python3 -m ryotaos code meeting --task "Todo アプリを作り、pytest テストを追加する" --max-roles 4 --max-time 5
python3 -m ryotaos code meeting --task "認証機能を追加する" --json
python3 -m ryotaos code auto --task "FizzBuzz の関数と pytest テストを作り、テストを通して" --workspace auto-fizzbuzz
python3 -m ryotaos code auto-approve --operation-id <operation_id> --confirm-phrase <confirm_phrase> --reauth
python3 -m ryotaos code e2e --task "TODO管理Webアプリを作って" --workspace coding-e2e-todo
python3 -m ryotaos code e2e --task "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って" --workspace fitness-e2e-live
```
- Tool: `list_skills` / `read_file` / `write_file` / `edit_file` / `list_files` / `run_tests` / `inspect_project` / `git_status` / `git_diff`
- ワークスペース外・秘密情報・任意シェルコマンドは拒否する
- テスト失敗は最大3回まで修正し、同一Tool・同一引数は重複実行しない
- 有料 API へのフォールバックはない。commit / push / PR / merge は行わない
- 自然言語から要件定義を生成し、`--review` で Multi-Agent Review を実行できる
- `code design` / `--design` で 8 役職の設計意見・リスク・代替案を生成し、計画・レビュー・PR 提案へ渡せる。同一実行の意見は独立検証ではないと明示する
- `code design --llm` でローカル Ollama の同一モデルを役職ごとに順次実行し、JSON Schema 検証・timeout・最大実行数・決定論的フォールバックを適用する。LLM の意見だけでは品質ゲートを通過させない（根拠・モデル名・実行時間を表示）
- PR 提案は `code pr-plan` で生成するが、実行は常に未実行・ユーザー承認必須
- 複数モデルの比較は `code evaluate`（別ワークスペース、ローカル Ollama のみ）
- Coding Agent 単独と Coding Agent + Multi-Agent Review の A/B 評価は `code ab-eval`（同じモデル・プロンプト・テスト条件、別ワークスペース、レポート JSON 保存）
- Issue / タスクから worktree・設計・実装・テスト・レビュー・PR 提案までを `code auto` で自律実行し、commit / push / PR / merge は high リスク承認（再認証 + 確認フレーズ + ワンタイムトークン）後の `code auto-approve` に限定する
- 自然言語から TODO / 筋トレ管理 Web アプリの生成・テスト・修正・ローカル起動・Docker Compose・Multi-Agent レビュー保存まで検証する `code e2e`
- 8 課題（バグ修正・pytest 調査・FastAPI・SQLite・React・TypeScript・Web アプリ生成・リファクタリング）を独立ワークスペースで実行し、成功率・時間・トークン・メモリ・セキュリティ違反を測る `code benchmark`。改善前後比較用の未見 holdout 4 課題は `code benchmark --suite unseen`
- `final` は Tool ではなく終了応答として正規化し、登録済み Tool のみ実行する。完了時は差分・必須ファイル・テスト成功・公開 API 互換・既存テスト不変を独立検証し、未達なら完了を拒否して不足条件を返す（`docs/execution_quality.md`）
- 実行を一意な `trace_id` で `data/logs/execution_traces.jsonl` に記録し、Tool・ファイル変更・テスト・Auto-fix・max_steps・完了判定の根拠を `/control` の実行トレース節で読み取り専用表示する。生出力・ファイル本文・秘密情報・絶対パスは保存しない（`docs/execution_trace.md`）
- Execution Trace と Failure Learning から 7日/30日単位の成功率・Tool成功率・未登録Tool率・max_steps到達率・Auto-fix成功率・完了検証失敗率・エラー分類・モデル別傾向・実行時間・トークンを `agent reliability` で読み取り専用集計する。サンプル不足時は傾向を断定しない（`docs/reliability_analytics.md`）
- Execution Trace と Failure Learning から反復 Tool 呼び出し・final Tool 誤用・公開 API 互換性違反・max_steps 到達・ファイル未編集完了・テスト失敗後の修正未完了を `agent patterns` で読み取り専用検出する。関連 trace_id と件数を保持し、同じ trace の重複は数えない（`docs/failure_patterns.md`）
- 失敗パターンから概要・発生回数・trace_id・再現条件・想定原因・改善案・受け入れ条件・優先度を含む改善 Issue 下書きを `agent improvements` で生成する。重複候補を検出し、GitHub への自動作成は無効のまま（`docs/improvement_issue_generator.md`）
- `/control` に読み取り専用の Agent Reliability Dashboard を追加し、直近30日の成功率・失敗率・エラー分類・モデル別比較・失敗パターン・改善 Issue 候補・過去の改善結果を表示する（`docs/agent_control_center.md`）
- 改善前後の Benchmark を `agent verify` で比較し、Benchmark版・モデル・Tool Prompt・コンテキスト長・実行条件が一致する場合だけテスト成功率・Security・トークン・実行時間の差分と効果を判定する。条件不一致・指標不足は「効果不明」とし、`--save` 時のみ結果をローカルログへ追記する（`docs/improvement_verification.md`）
- Execution Trace → Failure Pattern → Reliability Analytics → Improvement Proposal → Approval を `agent self-improve` で統合し、run ごとの段階・状態・エラーを `data/self_improvement/runs/` へ保存する。採用はユーザー承認まで待機し、`--resume` は未実行の分析段階だけを安全に補完する（`docs/self_improvement_orchestrator.md`）
- 改善提案の詳細確認・採用・拒否・高リスク追加承認を Approval Center へ統合し、既存のプレビュー・一回限りトークン・監査チェーンを再利用する。`--accept` / `--reject` / `--additional-request` / `--additional-approve` と GUI の `/write/self-improve`（`gui --enable-self-improvement-write`）で操作でき、承認前の実装開始・提案のすり替え・高リスクの再認証なし承認を拒否する（`docs/self_improvement_approval.md`）
- 残りステップ・進捗チェックポイント・再計画イベントを記録し、履歴が長い場合は進捗要約で圧縮する Step Budget を備える。同一の未登録 Tool 呼び出しは再実行しない
- Coding Agent の失敗を分類・サニタイズ保存し、次回の同種タスクへ安全な固定ガイダンスだけを適用する Failure Learning（`code agent` / `code auto` で自動適用、`code failures` で確認）。安全ルール・承認は緩和しない
- タスク種別・難易度・リスクから8役職の動的チームを選択し、選択/除外理由とリスク根拠を記録する `code team` / `code design --llm --team`。安全ルールは緩和せず、高リスク時は承認を追加する
- 必要な役職だけを選んで会議を進行し、意見・不一致・CEO の最終決定・実行計画案を返す `code meeting`。役職数・呼び出し数・時間の上限と、高リスク時の停止・承認要求を備え、結果は常に未承認・実行不可
- 詳細: `docs/local_coding_agent.md` / `docs/execution_quality.md` / `docs/model_evaluation.md` / `docs/agent_performance_evaluation.md` / `docs/agent_benchmark.md` / `docs/execution_trace.md` / `docs/reliability_analytics.md` / `docs/failure_patterns.md` / `docs/improvement_issue_generator.md` / `docs/improvement_verification.md` / `docs/self_improvement_orchestrator.md` / `docs/self_improvement_approval.md` / `docs/failure_learning.md` / `docs/team_selection.md` / `docs/meeting_orchestrator.md` / `docs/autonomous_development.md` / `docs/coding_agent_e2e.md` / `docs/local_llm_role_review.md`

### Web App Generator (CLI)
自然言語の仕様から、ローカルで起動できるフルスタック TODO アプリまたは筋トレ管理アプリ（FastAPI + SQLite + React/Vite + Docker Compose）を `data/workspace` 配下に生成する。筋トレ管理は複数ページ（記録 / 履歴 / 分析）、CRUD、フォーム検証、成長グラフ、API 接続、backend/frontend テスト、README、ローカル起動確認まで含む。
```bash
python3 -m ryotaos code webapp \
  --spec "TODO管理アプリ。タスクを追加・完了・削除できる。" \
  --workspace todo-app \
  --title "My TODO"
```
- 生成できるのは TODO アプリと筋トレ管理アプリ。非対応の仕様はエラー終了する
- 既存ファイルがある場合は `--force` なしで拒否する。秘密情報・`.env` は生成しない
- 生成物は `data/workspace` に閉じ、commit / push は行わない。起動は README の手順で手動実行する
- 筋トレ管理アプリは種目・重量・セット・回数・日付・メモの CRUD、履歴検索、種目別の最大重量/ボリューム成長グラフ（SVG）、`/api/workouts/progress` を含む
- E2E 検証: `python scripts/webapp_e2e.py --workspace webapp-e2e-script`（TODO）、`code e2e`（TODO / 筋トレ管理）。`code e2e` はテスト失敗時に Coding Agent で最大3回まで安全に自動修正する
- 詳細: `docs/web_app_generator.md` / `docs/web_app_generator_e2e.md`

### Multi-Agent Review (CLI)
既存の 8 役職レジストリを再利用し、コード差分と実際のテスト結果から役職別レビューを生成する。通常は PM / CTO / Engineer / QA、重要な変更は Security / DevOps も参加する。
```bash
git diff main...HEAD > /tmp/change.diff
pytest -q > /tmp/tests.log 2>&1
python3 -m ryotaos review --diff /tmp/change.diff --test-log /tmp/tests.log
python3 -m ryotaos review --diff /tmp/change.diff --test-log /tmp/tests.log --json
```
- 各役職は評価・根拠・懸念・代替案・推奨判断を出力する
- テスト結果未提供・失敗時は `request_changes`、危険パターンや削除時は `needs_user_approval`
- LLM・外部 API・DB 書き込みなし
- 8 役職の設計意見は `code design` と `--design` で Coding Agent の計画・レビュー・PR 提案へ接続する（同一実行の意見を独立検証として扱わない）
- `code design --llm` ではローカル LLM の役職別レビューを参考情報として追加できる。LLM は承認必要性の追加のみ可能で、品質ゲート通過には使わない
- 詳細: `docs/multi_agent_review.md` / `docs/multi_agent_coding.md` / `docs/local_llm_role_review.md`

### Focus System (CLI)
集中セッション・学習目標・同意ベースのアプリ使用ログをローカルの `data/focus.db` に記録し、分析と Soft Focus の改善提案を行う。
```bash
python3 -m ryotaos focus goal set --daily-minutes 60 --weekly-minutes 300
python3 -m ryotaos focus session start --topic "OS" --goal-minutes 45
python3 -m ryotaos focus session end --minutes 40
python3 -m ryotaos focus session reflect --note "集中できた" --rating 4
python3 -m ryotaos focus status
python3 -m ryotaos focus analyze --days 7
python3 -m ryotaos focus suggest --days 7
```
- アプリ使用ログは `focus consent enable --confirm` の明示同意後のみ記録する。撤回しても既存ログは消さない
- 記録・分析・提案のみで、アプリを強制終了・制限しない（強制制限は OS 権限/API の確認後に別 Issue）
- 一時停止・再開は `focus session pause/resume`、休憩時間は実集中時間から除外する
- GUI は `gui` で `/focus` を表示し、操作は `gui --enable-focus-write` の Approval-first Write 経由（loopback 限定・既定は読み取り専用）
- Adaptive Focus は `focus adaptive show` で時間帯・アプリ切り替え・休憩復帰を根拠付きで提案し、`focus adaptive apply --confirm` または GUI 承認フローでのみローカル設定を変更する（自動変更・強制制限なし）
- Focus Experiment は `focus experiment create/record/compare` で条件 A/B の集中時間・中断・進捗・主観評価・疲労を比較する（自己記録の傾向であり結論を断定しない）
- macOS のアプリ強制制限は未実装（調査結果と前提条件は `docs/macos_app_restriction.md`。OS 回避や強制終了は行わない）
- Agent Control Center は `agent control` と `/control` で Agent 別実行履歴・Skill 履歴・エラー分類・実行時間・Tool Calling 成功率・モデル使用状況（トークン・推論時間）・Coding Agent 実行トレース（trace_id 単位のタイムライン、失敗原因、完了判定、Security）を表示する。`/control` ではタスクを入力して8役職の設計レビュー（意見・根拠・懸念・代替案・意見の相違・最終判断・承認待ち・最新テスト結果）に加え、自律開発タスクの状態・レビュー・意見の相違・テスト・再試行・工程別時間・トークン・高リスク承認状況も読み取り専用で確認できる（`docs/agent_control_center.md`）
- Focus × Study 連携は `focus study tasks/start/review/finish` で学習タスクから集中を開始し、終了後のユーザー完了確認でのみ学習履歴を更新・未完了分を繰り越す（`docs/focus_study_integration.md`）
- ローカル GUI は PWA manifest / Service Worker により iPhone のホーム画面に追加できる。`gui --readiness` で接続準備を確認でき、個人データはキャッシュしない。到達できない場合は Service Worker が再起動案内を表示する。承認フローのログインは最大30日の HttpOnly Cookie で保持し、外部公開・公開設定は自動変更しない（`docs/pwa_iphone.md`）
- LLM・有料 API・外部送信なし。全コマンドで `--json` 対応
- 詳細: `docs/focus_system.md` / `docs/focus_gui.md` / `docs/focus_adaptive.md` / `docs/focus_experiment.md` / `docs/macos_app_restriction.md` / `docs/pwa_iphone.md` / `docs/focus_study_integration.md`

### Main Agent (CLI)
既存の Skill Registry を再利用し、自然言語の指示を学習・計画・フィットネス・就活・知識・Daily Assistant・通知候補・試験問題生成の Skill に振り分ける。外部 API / LLM は使わず、ローカルで決定論的に動作する。
```bash
python3 -m ryotaos agent intents
python3 -m ryotaos agent route "今日のTODO"
python3 -m ryotaos agent ask "今日のTODO"
python3 -m ryotaos agent ask "学習状況"
python3 -m ryotaos agent ask "「数学」を45分勉強した" --execute
python3 -m ryotaos agent ask "筋トレ状況"
python3 -m ryotaos agent ask "フィットネス分析 14日"
python3 -m ryotaos agent ask "ベンチプレスの目安"
python3 -m ryotaos agent ask "「ベンチプレス」を60kgで8回記録" --execute
python3 -m ryotaos agent ask "就活の期限"
python3 -m ryotaos agent ask "就活の状況"
python3 -m ryotaos agent ask "面接予定"
python3 -m ryotaos agent ask "就活TODOを「ESを添削する」で追加" --execute
python3 -m ryotaos agent ask "今日のTODO" --json
python3 -m ryotaos agent ask "知識を検索「機械学習」"
python3 -m ryotaos agent ask "知識に質問「機械学習とは」"
python3 -m ryotaos agent ask "ナレッジ一覧"
python3 -m ryotaos agent ask "今日のまとめ"
python3 -m ryotaos agent ask "通知"
python3 -m ryotaos agent ask "「OS」の試験問題を作って"
python3 -m ryotaos agent ask "今週の勉強どう？"
python3 -m ryotaos agent ask "行動パターン"
python3 -m ryotaos agent ask "先週と比較"
python3 -m ryotaos agent ask "改善提案"
python3 -m ryotaos agent ask "実験結果"
python3 -m ryotaos agent ask "適応計画"
python3 -m ryotaos agent propose "改善提案 <proposal_id> を採用して"
```
- 読み取り操作は即時実行し、書き込み操作は `--execute` を付けた場合のみ実行する
- 改善システムの読み取りは `personal.improvement` Skill にルーティングし、操作案はプレビュー・承認フローへ渡す（操作案作成のみでは DB を変更しない）
- 改善提案・実験・計画調整案の対象が曖昧な場合は推測せず ID の確認を返す
- 必須情報が不足する場合は実行せず、確認質問を返す（例: 科目名、学習時間、種目、回数）
- 意図を特定できない場合は対応例を返す
- `agent route` は実行計画（意図・Skill・payload）だけを表示する
- `agent intents` で対応する意図・Skill・読み取り/書き込みを確認できる
- 日付は `今日` / `明日` / `12/20` / `2026-12-20` などに対応し、`--today` で基準日を固定できる
- 個人情報はローカルのみ。外部送信・削除・任意シェル実行は行わない
- 現時点では単一ステップのルーティングのみ。複数ステップのタスク分解は未実装

### Knowledge Management (CLI)
PDF・Markdown・テキストをローカルの `data/knowledge.db` に取り込み、抽出的要約・タグ・全文検索・出典付き抜粋回答・Obsidian 向け Markdown 書き出しを行う。外部 API / ネットワーク取得は行わない。
```bash
python3 -m ryotaos knowledge add --title "機械学習の基礎" --content "本文" --kind article --tag AI
python3 -m ryotaos knowledge add --title "メモ" --file notes.md --tag memo
python3 -m ryotaos knowledge import ~/Documents/papers --recursive --tag paper
python3 -m ryotaos knowledge list --tag AI
python3 -m ryotaos knowledge search 機械学習
python3 -m ryotaos knowledge search 機械学習 --tag ai --json
python3 -m ryotaos knowledge ask "機械学習とは"
python3 -m ryotaos knowledge ask "深層学習とは" --tag ai --json
python3 -m ryotaos knowledge show <SOURCE_ID>
python3 -m ryotaos knowledge edit <SOURCE_ID> --title "新しいタイトル" --summary "手動要約"
python3 -m ryotaos knowledge tag <SOURCE_ID> --add ai --remove memo
python3 -m ryotaos knowledge tags
python3 -m ryotaos knowledge stats
python3 -m ryotaos knowledge export --out ~/vault/inbox
python3 -m ryotaos knowledge export <SOURCE_ID> --out ~/vault/inbox
```
- 種別は `note` / `article` / `pdf` / `book` / `video` / `youtube` / `other`
- 取り込みは `.md` / `.markdown` / `.txt` / `.pdf`。PDF はローカルの `pdftotext`（poppler）が必要
- 要約はローカル抽出的（決定論的、外部APIなし）。`--no-summary` で無効化、`--summary` で手動指定
- 検索は SQLite FTS5 trigram。短い語は LIKE にフォールバックし、タグ・種別で絞り込める
- `knowledge ask` は検索候補の本文・要約から質問語に合う文を抽出し、回答と出典（ID・タイトル・タグ）を返す。外部LLM・埋め込みは使わず、回答文は既存ソースの文だけで構成する
- 検索・一覧・統計・回答・詳細表示は DB を作成・更新しない（存在しない場合はエラー）
- Obsidian 書き出しは YAML frontmatter 付き Markdown を指定ディレクトリに生成する（vault の自動同期はしない）
- 本文 SHA-256 で重複登録を防止。既存データは削除しない
- 個人データはローカルのみ。URL/YouTube の自動取得・外部送信は行わない
- Main Agent から `知識を検索「...」` / `知識に質問「...」` / `ナレッジ一覧` / `ナレッジの統計` をルーティングできる
- Skill Registry では `knowledge.base` として利用できる

### Coding Agent (CLI)
Issue/タスクからブランチ作成、パッチ適用、テスト、PR 手順の提示までを扱う。v1 は dry-run を既定とし、コード生成・commit・push・PR 作成・merge は自動実行しない。
```bash
python3 -m ryotaos code status
python3 -m ryotaos code plan --task "hello を更新" --patch fix.diff
python3 -m ryotaos code plan --issue 64 --patch fix.diff --test "python3 -m pytest -q"
python3 -m ryotaos code apply --task "hello を更新" --patch fix.diff --test "python3 -m pytest -q"
python3 -m ryotaos code plan --task-file task.md --patch fix.diff --json
```
- `code plan` は読み取り専用。リポジトリ状態、ブランチ名、パッチ検証、推定テスト、手順、警告を表示する
- `code apply` は明示時のみ、クリーンな worktree でブランチ作成・パッチ適用・テスト実行を行う
- パッチはユーザー提供の unified diff。LLM / 外部APIによるコード生成は行わない
- Issue は `--issue` で `gh issue view` から読み取る（gh の認証が必要）
- commit / push / PR 作成 / merge / force-push / 削除は自動実行せず、次のコマンドとして表示する
- dirty worktree、base 不在、ブランチ重複、パッチ不正、テスト失敗を検出して停止する。テスト失敗時は変更を worktree に残す
- git は読み取り・適用の許可コマンドのみ、シェル実行なし（引数リスト）。テストコマンドは `--test` で明示指定する
- テストコマンドは `pyproject.toml` / `pytest.ini` / `tox.ini` / `tests/` / `package.json` / `Cargo.toml` / `go.mod` から推定する

### Backup & Recovery (CLI)
SQLite のバックアップ・検証・復元・保持管理を行う。詳細は [docs/backup_recovery.md](docs/backup_recovery.md)。
```bash
.venv/bin/python -m ryotaos backup create --label "before study"
.venv/bin/python -m ryotaos backup create --include-files ~/Documents/notes
.venv/bin/python -m ryotaos backup list
.venv/bin/python -m ryotaos backup history
.venv/bin/python -m ryotaos backup verify <BACKUP_ID>
.venv/bin/python -m ryotaos backup restore-test <BACKUP_ID>
.venv/bin/python -m ryotaos backup restore <BACKUP_ID>                    # dry-run
.venv/bin/python -m ryotaos backup restore <BACKUP_ID> --db study.db --replace --confirm
.venv/bin/python -m ryotaos backup restore-files <BACKUP_ID> --source 0 --target ~/restore
.venv/bin/python -m ryotaos backup prune --keep-last 14 --keep-days 30    # dry-run
.venv/bin/python -m ryotaos backup prune --keep-last 14 --keep-days 30 --apply
```
- SQLite Online Backup API で `data_root` 直下の DB を取得し、WAL/SHM は直接コピーしない。0 行の DB も取得する
- バックアップ先は既定で `data_root/backups/`。ディレクトリは `0700`、ファイルは `0600` を目指す
- `manifest.json` にサイズ・SHA-256・`integrity_check` を保存し、`verify` / `restore-test` で検証する
- `restore` / `restore-files` / `prune` は既定で dry-run。DB の既存上書きには `--replace`、実行には `--confirm` / `--apply` が必要
- 既存 DB を復元する前に `pre-restore` バックアップを自動作成し、置換途中の失敗時はロールバックする
- 復元前に GUI / Watcher を停止する。復元後の自動再起動は行わない
- ファイルバックアップは `--include-files` で明示したものだけ。シンボリックリンクは拒否する
- 自動定期実行・クラウド同期・暗号化は未実装。バックアップは個人データを含むため外部共有しない

### Local GUI (CLI)
学習・フィットネス・就活・知識・計画のローカルデータを、ブラウザから確認する。標準ライブラリのみで動作し、外部通信・JavaScript・CDN は使わない。
```bash
python3 -m ryotaos gui                 # http://127.0.0.1:8765
python3 -m ryotaos gui --port 8899
python3 -m ryotaos gui --check         # サーバーを起動せずデータ読み取りだけ検証
python3 -m ryotaos gui --readiness     # iPhone 接続に必要な PWA / 安全設定を確認
python3 -m ryotaos gui --enable-dry-run       # 承認フロー（Dry-run）
python3 -m ryotaos gui --enable-domain-write  # 学習・生活データを承認後に書き込み（loopback限定）
python3 -m ryotaos gui --enable-university-write  # 大学ファイル移動を高リスク承認後に実行（loopback限定）
```
- ページ: ダッシュボード / 今日 / 通知 / アシスタント / 試験問題 / 学習 / フィットネス / 就活 / 知識 / 計画
- ダッシュボード: 今日のTODO、学習計画と進捗、Study Analytics、Fitness、Career、講義ジョブ、Watcher状態、RyotaOSバージョン
- Watcher状態は macOS の launchd を読み取る。Docker / 非 macOS では「確認対象外」と表示する
- 知識は一覧・全文検索・タグ絞り込み・詳細表示に対応
- アシスタントは自然言語の読み取り操作を実行し、試験問題ページはノート・過去問から問題を生成する（結果は保存しない）
- SQLite は `mode=ro` で接続し、DB が無い場合は作成しない
- 通常ページは GET/HEAD のみ。書き込みモードでは `/write` 配下の POST をログイン・CSRF・Origin 検証付きで許可する
- loopback（`127.0.0.1` / `localhost` / `::1`）でのみ起動し、Host ヘッダーも loopback のみ許可する
- 全データを HTML エスケープし、CSP / nosniff / no-store / frame 拒否を付与
- 既定は読み取り専用。`--enable-dry-run` で承認フロー、`--enable-focus-write` で Focus、`--enable-domain-write` で学習・筋トレ・就活・知識・Focus、`--enable-university-write` で大学ファイル移動（高リスク承認後）を反映できる。いずれも loopback 限定・同時指定不可・ログインは最大30日の HttpOnly Cookie で保持する（`docs/approval_first_gui_write_review.md` / `docs/university_organization.md`）

### Docker (CLI / GUI)
CLI と読み取り専用 GUI をコンテナで実行する。個人データはイメージに含めず、ホストの `./data` を bind mount する。
```bash
mkdir -p data logs
docker compose build
docker compose run --rm ryotaos study status
docker compose run --rm ryotaos gui --check
RYOTAOS_UID=$(id -u) RYOTAOS_GID=$(id -g) docker compose --profile gui up gui
```
- GUI は `http://127.0.0.1:8765`。ホスト側の公開ポートは既定で `127.0.0.1` のみ
- `./data` / `./logs` を書き込み可能で mount し、`./config` は読み取り専用で mount する
- コンテナは非 root（既定 uid/gid 10001）、capability 全削除、`no-new-privileges`、root filesystem 読み取り専用（`/tmp` のみ tmpfs）。Linux では `RYOTAOS_UID` / `RYOTAOS_GID` をホストに合わせる
- GUI はコンテナ内でのみ `0.0.0.0` に bind する（`--allow-container-bind`）。Host ヘッダーは loopback のみ許可し、外部公開しない
- `docker build --target test .` でイメージ内の ruff + pytest を実行する。CI でも test / runtime イメージをビルドする
- 講義パイプライン（mlx-whisper / ffmpeg）は Linux コンテナの対象外。`gh` CLI も含めない
- データ・ログ・`config/settings.json` は `.dockerignore` でイメージから除外する

### リリース / GHCR
バージョンは `core/version.py` の `__version__` を唯一の源とする。`pyproject.toml` と Dockerfile の既定値はテストで同期を確認する。
```bash
python3 -m ryotaos --version
ruff check . && pytest
git tag -a v0.1.0 -m "RyotaOS v0.1.0"
git push origin v0.1.0
```
- `v*` タグの push 時だけ `.github/workflows/release.yml` が runtime イメージを GHCR へ公開する
- 通常の push / PR では公開しない。タグ作成も自動化しない
- 公開先は `ghcr.io/<owner>/<repo>:<version>`。安定版のみ `:latest` も更新する（`v0.1.0-rc1` などは version のみ）
- イメージは linux/amd64 のみ。GitHub Release の作成や複数アーキテクチャ対応は未実装
- GHCR パッケージの公開範囲は GitHub の Packages 設定に従う（既定は private）
- リリース前に version / pyproject / Dockerfile の一致、`ruff check .`、`pytest` を確認する

### 環境構築 (.venv)
```bash
brew install uv
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install mlx-whisper
```
- `python3 -m venv` は Python 3.14 で pip の導入に失敗したため、uv を使う

### Downloads Watcher の常駐化 (launchd)
```bash
./services/downloads_watcher/service.sh install     # 登録・起動(ログイン時に自動起動)
./services/downloads_watcher/service.sh status      # 状態確認
./services/downloads_watcher/service.sh logs        # ログを見る
./services/downloads_watcher/service.sh uninstall   # 解除
python -m ryotaos watcher start                     # 上と同じ(install)
python -m ryotaos watcher stop                      # 上と同じ(uninstall)
python -m ryotaos watcher status
python -m ryotaos watcher logs
```
- ログは `logs/downloads_watcher.log`
- スクリプトを更新したら `install` をやり直す
- `Operation not permitted` が出たら、フルディスクアクセスに `/bin/bash` を追加する


## Agent Performance Dashboard

`/control` は `data/benchmark/*-report.json` の実測Benchmark結果（モデル・タスク別成功率、平均実行時間、修正回数、メモリ、失敗分類、Tool Calling成功率）と、`data/workspace/*-ab-report.json` の Multi-Agent Review あり/なしA/B比較を読み取り専用で表示します。レポート未作成時は補完せず空表示とし、破損JSONはスキップします。


## GUI App Builder

`/builder` で自然言語のアプリ要件（TODO管理または筋トレ管理）を入力すると、`data/workspace` 配下の専用ワークスペースへWebアプリを生成します。画面構成、生成ファイル、テスト結果、auto-fix履歴、起動状態、エラー、承認待ちを確認でき、最新結果は `data/builder/*-builder-report.json` に保存されます。GUIビルダーは生成のみを行い、既存ワークスペースは上書きしません。テスト・auto-fix・起動確認は `code e2e` を利用してください。
