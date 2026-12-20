# Benchmark 変更履歴

Benchmark の仕様変更を版ごとに記録する。版が異なる結果は同一条件の比較として扱わない。

## v2（2026-12-20）

- React 課題: 公開仕様に `type="number"`、`value`/`onChange`、`Number(...)`/`parseFloat(...)` を明記し、hidden test の数値入力要件と整合させた。hidden test 実装は公開プロンプトへ渡さない。
- Refactoring 課題: 公開仕様に既存公開関数名・引数・戻り値・挙動の互換性維持と既存テスト不変更を明記した。
- Web App / 在庫 / TypeScript 課題: 公開プロンプトと受け入れ条件を hidden test の必須要件に合わせて明示した。
- 実行前の `validate_benchmark_spec()` を追加（ID重複、runner、受け入れ条件、hidden test非埋め込み、必須用語整合）。
- 課題ごとの評価条件、seed/hidden test digest、モデル量子化・コンテキスト長・実行コンテキスト長をレポートへ記録。
- 変更履歴をレポート (`benchmark_changes`, `conditions.benchmark_changelog`) と本文書へ保存。

## v1（2026-12-19）

- 初版8課題（seed・公開プロンプト・hidden pytest）と基本指標を定義。
- 独立ワークスペース、モデルメモリ、Security違反、Auto-fix集計、失敗分類を追加。
