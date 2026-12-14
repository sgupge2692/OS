# RyotaOS 統合開発仕様書 / Agent Handoff

Version: 0.1 (2026-12-14)  
Status: 設計案。既存実装・Git状態は実機で再確認すること。

## 0. この文書の使い方
この文書をCoding Agentに渡し、まずリポジトリの現状を調査させ、Issue単位で実装させる。未実装機能を完成済みと扱わない。既存コードを勝手に削除・上書きしない。PRの作成までは自動化可能だが、mainへのマージ、既存データの削除、外部サービスへの送信はユーザー承認を要求する。

## 1. プロジェクト概要
- 名称: RyotaOS / GitHub repository: https://github.com/sgupge2692/OS
- ローカルの最終確認候補: `~/Desktop/01_Development/OS`。旧 `~/Desktop/OS` と混同しない。
- 目的: 学習、健康・筋トレ、就活、開発、ファイル・知識・予定管理の反復作業を自動化する個人向けOS。
- 開発方針: 使用駆動で課題を発見し、Issue駆動で実装。小さなSkillの品質向上によってAgent全体の能力を上げる。
- 初期実行: Apple Silicon Mac / Python CLI。将来: Docker、Web UI、アプリ、配布・商品化。
- 初期ユーザーは1人。複数ユーザー対応を見越して設定・データ・実行コードを分離する。

## 2. 既存資産と確認事項
### 実行成功の報告があるもの
- `skills/media/video_to_audio.py`: ffmpegによる MP4→AAC/M4A、128kbps。実際に複数のOS講義動画を変換済み。
- `skills/university/transcribe.py`: `mlx_whisper`、日本語、デフォルト `mlx-community/whisper-medium-mlx`、時刻付きTXT、`--out-dir`、`--model`、`--force`。過去に文字起こし成功。
- `skills/university/course_generator.py`: 存在の報告あり。仕様・実装は必ず実ファイルで確認。
- 旧 `~/Desktop/multimedia_auto.sh`: Downloadsを30秒間隔で監視し、ffmpeg変換・ファイル移動。移植時の参考資料。古いコードに `<br>` 混入の疑いがあったため直接実行しない。
- `fswatch` はHomebrewでインストールした履歴あり。現環境で存在確認。
- `my_ai_agent.py`: 過去に司令塔候補として言及。所在、コード、実装能力は未確認。
### Git履歴
- GitHubリポジトリ作成、bootstrapコミット、動画音声化SkillのPRマージまで実施した報告あり。
- 旧コミット `c55c3cf`（bootstrap）、`c04b41d`（video-to-audio）。現HEADは要確認。
- GitHub認証は `sgupge2692` を使用。以前 `Ryochan0122` による403が発生。
### 環境
- Homebrew Python 3.14でpip/ensurepipに問題があった。3.12の標準venv作成も失敗した履歴あり。
- `uv venv` で環境作成に成功した履歴あり。古い仮想環境を固定パスで参照しない。
- 現在の `.venv` に `mlx-whisper` がインストール済みかは再確認。
- 音声化はPython標準ライブラリとffmpegで動く。文字起こしはmlx-whisper等の依存が必要。

## 3. 全体アーキテクチャ
```
User / CLI / GUI / Event
        |
Main Agent (intent, planning, policy, registry)
        |
Orchestrator (task graph, retries, progress, audit)
        |
Skill Registry -> independent Skills
        |
Adapters (filesystem, GitHub, calendar, LLM, storage)
        |
Local Data / SQLite / Files / Logs

Background services (watcher, scheduler, notifier)
        -> emit events -> Orchestrator
```
- Agent: 意図理解、スキル選択、タスク分解、結果評価。危険操作の承認を取得。
- Skills: 独立した再利用可能な単機能処理。AI不要なものは決定論的実装。
- Services: 常駐監視、定期実行、通知。実作業をSkillに委譲。
- Orchestrator: 順序制御、状態、再試行、冪等性、失敗時の再開。
- Adapters: 外部依存を抽象化。macOS専用のfswatch/launchdとDocker内のwatchdog等を交換可能に。

## 4. 推奨リポジトリ構成
```
OS/
  README.md
  pyproject.toml
  .gitignore
  .env.example
  agents/
    main_agent.py
    coding_agent.py
  core/
    registry.py
    orchestrator.py
    events.py
    config.py
    policy.py
    state.py
  skills/
    media/video_to_audio.py
    university/transcribe.py
    university/course_generator.py
    university/study_planner.py
    university/anki_generator.py
    fitness/workout_logger.py
    fitness/workout_planner.py
    career/application_tracker.py
    coding/test_runner.py
    system/file_organizer.py
  services/
    downloads_watcher.py
    lecture_pipeline.py
    scheduler.py
    notifier.py
  adapters/
    llm.py
    github.py
    filesystem.py
  config/
    settings.example.yaml
    courses.example.yaml
  docs/
    vision.md
    architecture.md
    roadmap.md
    ADR/
  tests/
    unit/
    integration/
    fixtures/
  scripts/
  .github/
    workflows/ci.yml
    ISSUE_TEMPLATE/
    pull_request_template.md
```
`data/`, `logs/`, `.venv/`, `.env`, caches, media, transcripts, personal records and secrets are ignored by Git. Empty dirs are not tracked by Git; use `.gitkeep` only when needed. Do not commit lecture recordings or personal information.

## 5. Skill契約
各Skillは共通メタデータと入出力を持つ。Python APIとCLIを提供する。
- `name`, `version`, `description`, `input_schema`, `output_schema`, `capabilities`, `risk_level`。
- `run(input, context) -> SkillResult`。結果: `status`, `outputs`, `warnings`, `errors`, `duration_ms`, `trace_id`。
- エラーは構造化し、CLIでは非ゼロ終了コード。stdoutに機械可読JSONを出すオプションを用意。
- 入力検証、パスの安全性、タイムアウト、既存出力の扱い、再実行時の冪等性を明示。
- 司令塔は任意のシェルコマンドを無制限実行しない。登録済みSkillと許可された引数を基本にする。
- Skillは外部LLMに依存しない限り、LLMなしで単体テスト可能にする。

## 6. MVP: 講義動画自動処理
### 6.1 ユースケース
ユーザーがDownloadsにOS講義動画をダウンロードすると、完了を検知し、音声化、文字起こし、科目別整理を行う。既存動画はCLIで一括投入できる。
### 6.2 目標フロー
```
Download detected -> stable/completed -> classify course
-> convert MP4 to M4A -> validate M4A
-> transcribe M4A to TXT -> validate TXT
-> organize original MP4/M4A/TXT -> record result -> notify -> idle
```
### 6.3 保存先
既定はユーザー設定の `DATA_ROOT/university/<course_id>/`。`DATA_ROOT` は初期例 `~/Desktop/01_Development/OS/data` だが絶対パスをハードコードしない。
- `lectures/`: 原動画
- `audio/`: m4a
- `transcripts/`: 時刻付きtxt
- `notes/`, `anki/`, `assignments/`, `exams/`: 将来用
- `course_id` は設定に登録する。日本語科目名とIDの対応を保存し、機械翻訳による勝手な英語名生成を必須にしない。
### 6.4 科目判定
`config/courses.yaml` の明示的なルールを優先する。例:
```
courses:
  operating_system:
    display_name: オペレーティングシステム
    filename_patterns: ["オペレーティングシステム", "Tp3", "Tp4", "Tp5", "Tp6", "Tp7", "Tp9"]
  multimedia_info_processing:
    display_name: マルチメディア情報処理
    filename_patterns: ["マルチメディア情報処理"]
```
これは例示であり、Tp番号が必ずOS科目とは限らない。複数一致・不明の場合は `inbox/unclassified/` に保留し、ユーザーに確認する。誤分類より保留を優先。
### 6.5 ダウンロード完了判定
- `.crdownload`, `.download`, `.part`, `.tmp` は処理対象外。
- `fswatch` 等でイベントを受けるが、イベントだけで完了とは判断しない。
- 同じファイルのサイズと更新時刻が連続観測で安定（例: 10秒間隔×3回）、かつ一定時間更新なし（例: 30秒）を確認。
- 読み取り可能性・ffprobeによるメディア検証を行う。安定判定はヒューリスティックであり100%の保証ではない。
- 既存ファイルの初回スキャンを行い、監視開始前に置かれた動画も拾う。
- イベント監視は待機中のサービスとして存続する。1件のジョブは処理後終了し、常駐プロセスは次のイベントを待つ。完全停止したプロセスは新規DLを検知できない。
### 6.6 変換と文字起こし
- ffmpegは `subprocess.run([...], check=True)` で安全に呼ぶ。シェル文字列を組み立てない。
- 音声出力は一時ファイルに書き、成功時にatomic rename。出力の存在、サイズ、長さ、音声ストリームを検証。
- 既存m4aが妥当ならスキップ。上書きは `--force` のみ。
- `transcribe.py` は `mlx_whisper`、`language=ja`、モデル選択可。タイムスタンプ付きTXTを出す。
- `.txt.part` から完了時にrename。空文字や異常終了は失敗として扱う。
- 原動画は音声とTXTの成功を確認してから移動。失敗時はDownloadsに保持する。
- 同名衝突では勝手に上書きせず、ハッシュ比較または別名保存。
### 6.7 状態・ログ
状態: `DISCOVERED`, `WAITING_FOR_DOWNLOAD`, `READY`, `CONVERTING`, `TRANSCRIBING`, `ORGANIZING`, `DONE`, `FAILED`, `NEEDS_REVIEW`。
SQLite等に `job_id`, source path, fingerprint/hash, course_id, status, timestamps, error, output paths を保存。ログは回転・容量制限・個人情報マスキング。
再試行は一時エラーのみ、回数上限（例: 3回）とバックオフ。重複イベントで二重実行しない。中断後再開できる。
### 6.8 CLI案
```
ryotaos lecture process "/path/video.mp4" --course operating_system
ryotaos lecture batch ~/Downloads --pattern 'Tp9*.mp4'
ryotaos watcher start
ryotaos watcher status
ryotaos watcher stop
ryotaos jobs list
ryotaos jobs retry JOB_ID
ryotaos skills list
```
最初は `python -m ...` で実装してよい。自然言語の入口は後からAgentに追加。
### 6.9 受け入れ基準
1. 既知のMP4でM4Aと時刻付きTXTが生成される。
2. 生成物が設定した科目の各ディレクトリに配置される。
3. 未完了DLを処理しない。
4. 既存出力は無断上書きしない。再実行で重複しない。
5. 文字起こし失敗時に原動画を失わない。
6. 不明科目は保留される。
7. スペース・日本語・括弧・Unicode正規化差のあるファイル名を扱える。
8. 複数動画の一括処理ができ、個別の成否を報告する。
9. ログとジョブ状態から失敗原因を追える。
10. Macログイン後の自動監視は明示的に有効化・停止できる。

## 7. 全機能バックログ（100案）
### 学習・大学 (1-20)
1 動画音声化; 2 文字起こし; 3 講義要約; 4 Anki化; 5 PDF要約; 6 試験問題生成; 7 試験逆算計画; 8 今日のページ数提案; 9 Moodle課題収集; 10 科目フォルダ生成; 11 講義動画リネーム; 12 学習時間記録; 13 GPAシミュレーション; 14 単位状況分析; 15 試験範囲管理; 16 レポート進捗; 17 学習ログ可視化; 18 苦手科目分析; 19 間隔反復; 20 シラバス解析。
### 筋トレ・健康 (21-35)
21 体重; 22 体脂肪率; 23 メニュー作成; 24 漸進的負荷; 25 PPL管理; 26 カロリー; 27 タンパク質; 28 増量計画; 29 減量計画; 30 BIG3推定; 31 停滞分析; 32 記録グラフ; 33 体重推移予測; 34 ジム出席; 35 疲労管理。
### お金 (36-45)
36 支出; 37 クレカ集計; 38 サブスク; 39 家計簿; 40 月次報告; 41 予算警告; 42 資産推移; 43 奨学金; 44 就活費用; 45 インターン収益。
### 就活 (46-60)
46 ES管理; 47 企業DB; 48 面接予定; 49 面接質問; 50 逆質問; 51 自己分析; 52 ガクチカ; 53 志望動機; 54 応募管理; 55 選考状況; 56 OB/OG履歴; 57 SPI計画; 58 Webテスト; 59 スカウト; 60 業界研究。
### 開発 (61-70)
61 Issue生成; 62 Issueから実装; 63 PR補助; 64 テスト実行; 65 エラー解析; 66 コードレビュー; 67 リファクタリング; 68 README生成; 69 APIドキュメント; 70 雛形生成。
### ファイル管理 (71-80)
71 Downloads整理; 72 PDF分類; 73 画像分類; 74 領収書分類; 75 スクショ整理; 76 重複検出; 77 不要ファイル候補; 78 構造可視化; 79 命名統一; 80 バックアップ。
### 生産性 (81-90)
81 今日のTODO; 82 明日計画; 83 週間レビュー; 84 月間レビュー; 85 習慣管理; 86 ポモドーロ; 87 集中時間; 88 優先順位; 89 未完了繰越; 90 目標管理。
### 知識 (91-100)
91 記事要約; 92 YouTube要約; 93 論文要約; 94 ブックマーク整理; 95 用語辞書; 96 知識グラフ; 97 Obsidian整理; 98 関連ノート; 99 学習履歴分析; 100 個人検索。
追加案: 筋トレ動画フォーム分析、自然言語によるSkill作成・配置、ダウンロード完了イベントバス、コース別保存先の任意指定、日次ダッシュボード、自然言語による学習ページ指定（例: 今日はp98-p100）。

## 8. 学習計画Skill詳細
入力: 科目、教材、開始ページ、終了ページ、試験日、可処分時間、難易度、進捗、休日、復習間隔。
出力: 日次ページ範囲、予想所要時間、復習日、未達繰越、進捗。
例: `今日はp98-p100` と入力したら該当ページを今日のタスクとして登録。試験日からの逆算計画はページ数だけでなく難易度と復習日を考慮。未達時は翌日以降を再計算し、元計画も履歴保存。

## 9. Fitness Skill詳細
体重、体脂肪率、運動種目、セット、重量、回数、RPE、疲労、睡眠、食事を記録。PPL、漸進的負荷、トレーニング履歴グラフ、目標追跡を提供。健康関連の提案は断定せず、安全性・休養を優先。動画フォーム分析は将来の任意機能で、映像は本人同意の範囲でローカル処理を優先。

## 10. Coding Agent詳細
自然言語要求 -> 要件と受け入れ基準 -> Issue -> feature branch -> 設計 -> 実装 -> lint/typecheck/tests -> 失敗分析・修正（回数上限） -> 差分レビュー -> commit -> push -> PR draft。
- リポジトリ内の許可範囲のみ編集。実行前に `git status` を確認し、ユーザーの未コミット変更を保護。
- mainへ直接コミットしない。rebaseは履歴整理のためであり「失敗の取り消し」ではない。破棄はrevert/reset等を状況に応じて慎重に選ぶ。
- `git push --force`, `rm -rf`, 秘密情報の公開、外部送信、課金API、mainへのマージは事前承認。
- テスト成功だけでなく要件と差分の整合性を確認。レビュー可能な小さなPRに分割。
- 最初は人間の承認付き半自動。信頼が確立した操作だけ自動化。

## 11. 開発プロセス・Gitルール
1. 生活上の課題からIssueを作成。背景、入力、出力、受け入れ基準、非目標を明記。
2. `git switch main && git pull --ff-only`、`git switch -c feature/<issue>-<slug>`。
3. 実装前に既存コード・テスト・設定を調査。不要な再実装を避ける。
4. 小さく実装、ユニット・統合テスト。`ruff`, `pytest`、必要なら `mypy`。
5. `git diff`, `git status`、ステージ対象確認、commit。
6. push、PR作成（`Closes #N`）、CI・レビュー、承認後マージ。
7. main更新、ブランチ整理、Issueを閉じる、変更履歴を記録。
Issueテンプレート: 背景 / 目的 / スコープ / 受け入れ基準 / テスト / リスク / 非目標。
PRテンプレート: 概要 / 変更 / テスト結果 / スクリーンショットまたはログ / 互換性 / リスク / 関連Issue。

## 12. 非機能要件
- 安全: ファイル削除・上書きは既定で禁止。dry-run、バックアップ、承認、パス許可リスト。
- 秘密: `.env`、トークン、個人データをGit管理しない。ログに認証情報を出さない。
- 移植性: 設定ファイル、環境変数、`pathlib`。macOS固有のコードはadapterへ。
- 信頼性: 冪等、atomic write、ジョブ再開、タイムアウト、リトライ、重複排除。
- 可観測性: 構造化ログ、進捗、失敗通知、ジョブ履歴。
- 性能: ファイルイベント監視、同時ジョブ数制限、長時間ML処理のキュー化。
- 品質: pytest、CI、ruff、型注釈、README使用例、実データを使わないテストfixture。
- 配布: uv/pyproject.tomlで依存固定。DockerはMLXのApple Silicon依存とLinux環境の非互換に注意。文字起こしbackendを差し替え可能にする（MLX / faster-whisper等）。
- プライバシー: 音声、履歴、就活情報、健康情報は既定でローカル。クラウド転送は明示的opt-in。

## 13. フェーズと優先順位
### Phase 0: 現状棚卸し（最優先）
- 正しいリポジトリ、branch、既存スクリプト、.venv、依存、データ場所、Git差分を確認。
- READMEと実装の差異を記録。既存動画やTXTを消さない。
### Phase 1: 講義MVP
1. `video_to_audio.py` の既存実装にテスト、失敗検知、上書き保護。
2. `transcribe.py` の依存再現、テスト、モデル設定。
3. `lecture_pipeline.py` により1コマンド化。
4. Course Organizerで科目別配置、曖昧判定の保留。
5. Downloads Watcherで完了検知、ジョブキュー、通知、launchd登録。
### Phase 2: 学習効率
PDF/文字起こし要約、Markdown、Anki、学習計画、進捗・復習。
### Phase 3: 日常管理
筋トレ記録・提案、就活管理、TODO・カレンダー連携。
### Phase 4: Agent統合
Skill Registry、自然言語ルーティング、タスク計画、実行確認、結果要約。
### Phase 5: Coding Agent
IssueからPRまでの承認付き自律開発。
### Phase 6: 配布・商品化
Web UI、Docker対応backend、ユーザー設定、オンボーディング、ライセンス・プライバシー・課金検討。

## 14. Coding Agentに渡す実行指示（コピペ用）
> あなたはRyotaOSの開発担当Coding Agentです。この仕様書を設計基準として使用してください。最初にGit状態と既存実装を読み取り専用で棚卸しし、実装済み/未実装/不明を明確にしてください。未コミット変更を保護してください。次にPhase 1のLecture Pipelineを最小のIssueとして設計し、受け入れテストを作り、専用feature branchで実装してください。既存のvideo_to_audio.py、transcribe.py、course_generator.pyを可能な限り再利用し、ハードコードされたユーザーパスを設定化してください。失敗時に原本を残し、出力検証・再実行の冪等性・日本語ファイル名対応を満たしてください。テスト結果と差分を提示し、PRを作成してください。mainへのマージ、ファイル削除、外部サービス送信、秘密情報操作は必ずユーザー承認を求めてください。各Issueは1つの責務に絞り、進捗と未解決リスクを報告してください。

## 15. 未決定事項
- 初期の実データ保存先は `OS/data/` か大学フォルダ外部か。推奨: 設定で両対応。
- 既存Course Generatorの実際のCLI・フォルダ名。
- Main Agentの現コードとLLM backend（Ollama/Gemini等）の実装状態。
- 常駐起動方法: macOS launchdを第一候補、Dockerでは別backend。
- 文字起こし品質の基準（固有名詞、誤字、タイムスタンプ精度）。
- 各機能の個人情報保存期間とバックアップ方針。
- 配布形態・ライセンス・料金は将来検証。収益性は未検証。

## 16. 最初の実機確認コマンド
```
cd ~/Desktop/01_Development/OS
pwd
git status --short --branch
git remote -v
find skills services -maxdepth 3 -type f
ls -la .venv/bin/python .venv/bin/activate 2>/dev/null
uv --version
ffmpeg -version
```
これらは読み取り専用。結果を確認してからIssue作成・実装に進む。
