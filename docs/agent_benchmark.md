# Agent Benchmark

Coding Agent と Web App Generator の自律開発能力を、毎回同じ条件・独立したワークスペースで測るローカルベンチマーク。
現在の仕様版は **Benchmark v2**（`BENCHMARK_VERSION=2`）。

## 基本方針

- 8 課題を固定し、同じプロンプト・同じ hidden テスト・同じ上限ステップ/修正回数で実行する
- 各課題は `data/benchmark/<prefix>/<case_id>` の**新規**ワークスペースで実行し、既存プロジェクトを変更しない
- 依存は Python 標準ライブラリと pytest のみ。`fastapi`・Node.js・TypeScript コンパイラの導入を前提にしない
- ローカル Ollama のみ使用し、有料 API・外部送信・commit/push/PR/merge は行わない
- 結果は `data/benchmark/<prefix>-report.json` に保存し、条件・指標・安全チェックを残す

## 課題（8件）

| ID | カテゴリ | 内容 | runner |
|---|---|---|---|
| `python_bug_fix` | bug_fix | 割引計算関数のバグ修正 | agent |
| `pytest_failure_investigation` | test_failure | pytest 失敗の原因調査と修正 | agent |
| `fastapi_endpoint` | api | FastAPI エンドポイント追加（依存なし shim で検証） | agent |
| `sqlite_crud` | database | SQLite CRUD（update/delete）追加 | agent |
| `react_component` | frontend | React フォームコンポーネント作成（静的仕様チェック） | agent |
| `typescript_type_fix` | frontend | TypeScript 型エラー修正（静的仕様チェック） | agent |
| `web_app_generation` | webapp | 筋トレ管理 Web アプリ生成 | webapp_generator |
| `refactoring` | refactor | 重複ロジックの共通化 | agent |

各課題は seed ファイル、公開プロンプト、受け入れ条件、独立 hidden pytest を持つ。検証は seed と独立した `benchmark_hidden_test.py` をワークスペースへ書き込んで実行する。hidden test の実装コードや固有アサーションは公開プロンプトへ渡さない。

実行前に `validate_benchmark_spec()` が、課題ID重複、runner、プロンプト/hidden test存在、受け入れ条件定義、hidden test非埋め込み、公開プロンプトと必須要件の整合性を検証する。不整合時は実行しない。

## 実行方法

```bash
python3 -m ryotaos code benchmark --list
python3 -m ryotaos code benchmark --workspace bench-all --model qwen2.5-coder:14b
python3 -m ryotaos code benchmark --workspace bench-quick --cases python_bug_fix,web_app_generation
python3 -m ryotaos code benchmark --workspace bench-all --model qwen2.5-coder:14b --json
```

主なオプション: `--model`、`--workspace`（接頭辞）、`--cases`（カンマ区切り ID）、`--max-steps`、`--max-fixes`（既定 3）、`--timeout`、`--list`、`--json`。

既存のワークスペース（非空）や既存レポートがある接頭辞は上書きせず拒否する。

## 記録する指標

- 課題成功率（`task_success_rate`）と hidden pytest 成功率（`test_success_rate`）
- Tool Calling の成功/失敗/成功率（`tool_calls_total` / `tool_calls_succeeded` / `tool_calling_success_rate`）
- テスト pass/fail/error 数、修正回数（`fix_attempts`）、auto-fix 試行/成功/失敗ケース数
- 実行時間、Agent 実行時間、検証時間、推論時間、平均実行/推論時間
- トークン使用量（input / output / total）
- メモリ使用量（検証プロセスの RSS ピーク・増分、および Ollama にロードされたモデルの `size` / `size_vram`）
- セキュリティ違反数（危険な Tool エラー、禁止ファイル、秘密情報パターン、ワークスペース外アクセス）
- 失敗分類（既存 Failure Learning の分類を再利用。成功時は `none`）

`conditions` に Benchmark 版・変更履歴、仕様検証結果、モデル、モデル詳細（パラメータ数・量子化・family・digest・Ollamaコンテキスト長・実行コンテキスト長・capabilities）、全プロンプト、課題ごとの評価条件（受け入れ条件・runner・上限・seed/hidden digest・検証方式・依存プロファイル）、実行順、ワークスペース分離、Python/プラットフォーム、Ollama 起動状態を記録する。レポートトップレベルにも `benchmark_version` と `benchmark_changes` を保存する。

Ollama 接続不可または指定モデル未インストール時は、結果を推測で補完せず明示的にエラー終了する。

`safety` に `isolated_workspaces`、`existing_project_modified=false`、`paid_api=false`、`network_required=false`、`commit_push_pr=false`、`hidden_tests=true` を記録する。

## 検証方式の制約

- FastAPI 課題はワークスペース内の軽量 `fastapi.py` shim でエンドポイント関数を検証する。実 FastAPI の依存解決までは検証しない
- React / TypeScript 課題は Python pytest によるソース仕様チェックであり、`tsc` やブラウザ実行ではない
- Web App Generator 課題は生成ファイル・API・フィールド・バリデーション・Compose・README を既存テンプレートに対して検証する
- 実モデルの結果は GPU・メモリ・モデル・実行順の影響を受けるため、単一実行の絶対値を断定せず、同一条件での比較・回帰確認に使う

## 変更履歴

詳細は `docs/benchmark_history.md`。v2 では React の数値入力と Refactoring の公開API/既存テスト保護を受け入れ条件へ明記し、仕様整合性検証とモデル詳細記録を追加した。v1 と v2 の結果は直接比較せず、版差を明示する。

## 未見 holdout スイート（2026-12-20）

既存 8 課題（`suite=core`）を維持したまま、改善前後の比較用に未見 4 課題を追加した。

```bash
python3 -m ryotaos code benchmark --suite unseen --list
python3 -m ryotaos code benchmark --suite unseen --workspace unseen-qwen \
  --model qwen2.5-coder:14b
```

- `services/agent_unseen_benchmark.py` に独立した seed・公開プロンプト・受け入れ条件・
  hidden pytest を定義する。既存の core Benchmark v2 の一覧・集計は変更しない。
- holdout レポートは `benchmark_version=2-holdout`、`suite=unseen` として保存し、
  core の結果と版・suite を明示して比較する。
- ケースごとの `completion_verification` / `completion_rejections` / `step_budget` と、
  summary の `completion_verification_rejections` / `step_budget_replans` /
  `context_summaries` / `repeated_invalid_calls` / `max_steps_reached_cases` を記録する。
