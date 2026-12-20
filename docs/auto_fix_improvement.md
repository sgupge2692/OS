# Auto-fix Improvement

テスト失敗時の修正ループを、生の pytest 出力だけに依存せず構造化された失敗分析と
修正履歴で改善する。LLM は使わず、ワークスペース内のファイルだけを解析する。

## 失敗分析

`core/test_failure_analysis.py` が pytest 出力から次を抽出する。

- 失敗したテスト名と失敗種別（`FAILED` / `ERROR`）
- エラー種別・メッセージ・ファイルパス・行番号
- トレースバックのフレームと、テストコードから呼ばれている関数/クラスの定義箇所
- 該当行周辺の関連コードスニペット（最大5件、各行を切り詰め）
- 失敗内容から作る `signature`

ワークスペース外のファイルは読まず、秘密情報らしき値は `[REDACTED]` に置換する。
失敗分析結果は `test_failure_analyses` として Agent 結果と Benchmark レポートに保存する。

## fix_history と再テスト

Agent は失敗ごとに `fix_history` へ次を記録する。

- `attempt`（1〜`max_fixes`、既定3）
- `failure_signature` と失敗テストの要約
- その試行で行った変更 Tool（`mutations`）
- 再テスト結果（`retest`: outcome / command / returncode / regression_ok）

同じ Tool・同じ引数の修正は `repeated_fix` として拒否し、再実行しない。
テストが通った場合は `regression_ok = true` を記録し、失敗したまま完成扱いにしない。
失敗時は構造化分析・fix_history・現在の修正回数をプロンプトへ返す。
