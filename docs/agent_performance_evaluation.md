# Agent Performance Evaluation（A/B 評価）

最終更新: 2026-12-19
Issue: #190

## 1. 目的

同じ課題・同じローカルモデル・同じプロンプト・同じテスト条件で、次の 2 方式を比較する。

- **A: Coding Agent 単独** — `LocalCodingAgent` のみで実装・テスト・修正する
- **B: Coding Agent + Multi-Agent Review** — A と同じ Coding Agent 実行後に
  決定論的 Multi-Agent 設計レビューとコードレビューを実行し、必要な場合のみ
  レビュー指摘を渡して最大 1 回の修正実行を行う

Multi-Agent Review が有利であるとは仮定せず、実測値と差分だけを保存する。
総合的な勝敗判定は行わず、指標ごとに確認する。

## 2. 実行

```bash
python3 -m ryotaos code ab-eval \
  --task "FizzBuzz の関数と pytest テストを作り、テストを通して" \
  --workspace ab-eval-live \
  --model qwen2.5-coder:14b \
  --json
```

| オプション | 内容 |
|---|---|
| `--task` / `--task-file` | 評価する同一タスク（必須） |
| `--model` | 評価に使う Ollama モデル（既定: 設定値） |
| `--workspace` | A/B ワークスペースとレポートの接頭辞。既存の非空ワークスペースは拒否 |
| `--max-steps` | 1 回の Agent 実行の最大ステップ数（既定 8） |
| `--max-fixes` | テスト失敗の最大修正回数（既定 3） |
| `--timeout` | LLM 応答タイムアウト秒（既定 180） |
| `--skip-install` | Web アプリを初期生成した場合の依存インストールを省略 |
| `--verify-command` | 共通の検証コマンド。未指定なら `python -m pytest -o addopts= -q` |
| `--json` | 評価レポート全体を JSON 出力 |

生成物:

- A: `data/workspace/<prefix>-a-single/`
- B: `data/workspace/<prefix>-b-review/`
- レポート: `data/workspace/<prefix>-ab-report.json`

タスクが Web App Generator の TODO / 筋トレ管理仕様に一致する場合は、
両方式の初期条件を揃えるため同じテンプレートを各ワークスペースへ生成し、
backend pytest を共通検証条件にする。それ以外のタスクは各ワークスペースで
`--verify-command`（既定: 上記 pytest）を実行する。

## 3. 再現性のための共通条件

レポートの `conditions` に以下を保存する。

- `same_model`: A/B で同じモデル名を使用
- `same_prompt`: 初回の Agent プロンプトが完全一致
- `same_tests`: 最終検証の種類が一致
- `same_baseline`: 初期ワークスペース生成結果が一致
- `separate_workspaces`: 別々の新規ワークスペースを使用
- `execution_order`: 実行順（固定で `A` → `B`）
- `review_type`: `deterministic_multi_agent_review`
- `llm_review_tokens`: `0`（現行の Multi-Agent Review は決定論的ルールのみ）

## 4. 評価指標

| 指標 | 定義 |
|---|---|
| `test_success_rate` | 最終検証の `passed / (passed + failed + errors)`。テスト 0 件は 0 |
| `bugs_found` | 最終検証の failed + errors + コードレビューの非 Security 懸念（重複除去） |
| `security_findings` | 設計レビューとコードレビューの Security 懸念（重複除去） |
| `implementation_time_ms` | Agent 実行・レビュー・必要時の修正実行までの実測時間 |
| `inference_time_ms` | LLM 呼び出しの実測時間（`wall_ms`、なければ `total_duration_ms`）の合計 |
| `token_usage` | `prompt_eval_count`（input）と `eval_count`（output）の合計 |
| `fixes` | Coding Agent のテスト失敗修正回数の合計 |

`LocalCodingAgent` の結果と `coding_agent.jsonl` には、`llm_calls`、
`tokens_in`、`tokens_out`、`inference_ms` を追加で記録する。

## 5. B のレビュー反映ルール

1. A と同じ初回プロンプトで `LocalCodingAgent` を実行する
2. `build_design_review` と `review_coding_result` を実行する
3. レビュー判定が `needs_user_approval`、または `requires_user_approval=True` の場合は
   自動修正せず `remediation_skipped_reason="user_approval_required"` を記録する
4. レビュー判定が `request_changes` かつ承認不要の場合のみ、同じモデルで
   指摘内容を渡した修正実行を最大 1 回行い、再度レビューする
5. `approve` / `approve_with_comments` は追加の自動修正を行わない

## 6. 実機検証（2026-12-19）

`qwen2.5-coder:14b`、タスク「FizzBuzz の関数と pytest テストを作り、テストを通して」、
`--workspace ab-eval-live-2 --skip-install --json` で実行。

| 指標 | A: Coding Agent 単独 | B: + Multi-Agent Review |
|---|---:|---:|
| test_success_rate | 1.0 (1 passed) | 1.0 (1 passed) |
| bugs_found | 0 | 1 |
| security_findings | 0 | 0 |
| implementation_time_ms | 83620 | 74317 |
| inference_time_ms | 83215 | 73914 |
| token_usage total | 8837 | 8809 |
| fixes | 0 | 0 |
| review decision | - | approve_with_comments |

- B はコードレビューで 1 件の非 Security 懸念を記録した。
- 両方式ともテスト成功・修正 0 回だった。
- 時間とトークンは B が小さくなったが、これは実行順（A→B）によるモデルの
  ウォームアップやキャッシュ、LLM 応答の非決定性の影響を受け得る。
  時間指標は参考値として扱い、複数回実行時の中央値などで確認する。
- レポート: `data/workspace/ab-eval-live-2-ab-report.json`

## 7. 制約

- 現行の Multi-Agent Review は決定論的ルールであり、レビュー自体の LLM トークンは 0。
- ローカル Ollama のみを使用し、有料 API へフォールバックしない。
- A/B は別ワークスペースを使い、既存データ・RyotaOS 本体を変更しない。
- commit / push / PR / merge は行わない。
- 1 回の評価はサンプル数 1 であり、統計的な優劣を示すものではない。

## 8. テスト

`tests/test_agent_ab_evaluation.py` で、共通条件、指標・差分・レポート保存、
`request_changes` 時の最大 1 回修正、承認必須時の修正スキップ、既存ワークスペース拒否、
Web アプリ初期生成の同一性、CLI JSON、デフォルト検証コマンドを確認する。
