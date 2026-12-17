# ローカルモデル評価（MacBook M4 / 24GB）

最終更新: 2026-12-17

## 1. 環境

| 項目 | 値 |
|---|---|
| Hardware | Apple M4 / Unified Memory 24GB（OS 表示 25.8GB） |
| Ollama | 0.33.3 |
| 計測時空きメモリ | 約 9.6GB |
| ネットワーク | ローカルのみ。有料 API 不使用 |
| 評価スクリプト | `python -m ryotaos llm bench` と追加プロンプト |

## 2. 利用可能なモデル

| モデル | サイズ | パラメータ | 量子化 | コンテキスト | 機能 | ライセンス |
|---|---:|---|---|---:|---|---|
| `gemma2:2b` | 1.63GB | 2.6B | Q4_0 | 8192 | completion | Gemma Terms of Use |
| `qwen2.5-coder:14b` | 8.99GB | 14.8B | Q4_K_M | 32768 | completion, tools, insert | Apache License 2.0 |
| `qwen2.5-coder:32b` | 19.85GB | 32.8B | Q4_K_M | 32768 | completion, tools, insert | Apache License 2.0 |

- `gpt-oss:20b` は未導入のため未評価。導入には追加ダウンロードが必要。
- `qwen2.5-coder:32b` は 19.85GB で、計測時の空きメモリ約 9.6GB を大きく超えるため実行しなかった。メモリプレッシャーを避ける判断。

## 3. 簡易ベンチ結果

`llm bench`（max 96 tokens）:

| モデル | Japanese | Python | JSON | 速度 | ロード後メモリ |
|---|---|---|---|---|---:|
| `gemma2:2b` | OK | OK | OK | 約 34〜40 tok/s | 1.84GB |
| `qwen2.5-coder:14b` | OK | OK | OK | 約 5.7〜6.9 tok/s | 9.52GB |

追加評価（max 160 tokens）:

| 項目 | `gemma2:2b` | `qwen2.5-coder:14b` |
|---|---|---|
| 日本語理解 | 良好 | 良好 |
| Python コード生成 | 簡潔だが説明混在 | 正確・簡潔 |
| TypeScript コード生成 | 動くが簡易 | 型付きで実用的 |
| React コード生成 | 動くが簡易 | 型付きで実用的 |
| Tool Calling | 非対応 | JSON 形式でツール名・引数を出力（`message.tool_calls` ではなく content に出る場合あり） |
| JSON 出力 | OK | OK |
| エラー修正 | 正しく修正 | 正しく修正 |
| 応答速度 | 約 33 tok/s | 約 6 tok/s |
| メモリ | 約 1.8GB | 約 9.5GB |
| 長文コンテキスト | 未評価 | 未評価 |

## 4. 所見

- `gemma2:2b` は高速で軽いが、コード品質とツール利用は限定的。要約・分類・簡単な修正向け。
- `qwen2.5-coder:14b` は 24GB 環境で実用的。コード生成・修正の主モデル候補。
- `qwen2.5-coder:32b` はメモリ不足のため未評価。実行する場合は他アプリを終了し、コンテキスト長を下げる必要がある。
- ツール呼び出しはモデルにより `message.tool_calls` と JSON content の両方があり得るため、Agent 側で両方を解釈する。
- 14B でも長いコード生成は時間がかかるため、タスク分割・最大トークン制限・タイムアウトが必須。

## 5. 推奨

| 用途 | モデル |
|---|---|
| 高速な要約・分類・簡単な修正 | `gemma2:2b` |
| コード生成・レビュー・テスト修正 | `qwen2.5-coder:14b` |
| 20B 級の高品質生成 | メモリ確保後に `qwen2.5-coder:32b` を検証 |

## 6. Coding Agent モデル比較

同じタスクを複数モデルで実行し、完了状態・テスト結果・修正回数・重複 Tool 呼び出し・
Tool 成功率・ステップ数・実行時間を比較できる。

```bash
python3 -m ryotaos code evaluate \
  --task "hello.py に greet を作り pytest テストを書く" \
  --model gemma2:2b --model qwen2.5-coder:14b --max-steps 8 --max-fixes 2
```

- モデルごとに `data/workspace/<prefix>-<model>/` の別ワークスペースで実行する
- スコアは完了 40 / テスト成功 30 / ファイル変更 10 / 信頼性 20（修正・重複で減点）の目安
- 実行時間はモデルのロード状態・他アプリのメモリ・プロンプト長で変動する
- 結果はローカルにのみ保存し、有料 API へフォールバックしない
- 24GB 環境の主候補は `qwen2.5-coder:14b`。32B はメモリ確保後に別途検証する

## 7. 再現方法

```bash
python -m ryotaos llm status
python -m ryotaos llm models
python -m ryotaos llm bench --model gemma2:2b --model qwen2.5-coder:14b
```

計測はモデルのロード状態・他アプリのメモリ使用量・プロンプト長で変動する。
結果は絶対的な性能比較ではなく、この環境での目安として扱う。
